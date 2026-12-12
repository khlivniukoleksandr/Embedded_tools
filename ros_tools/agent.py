"""ROS 2 агент Embedded Dev Toolkit.

Запускається системним python3 у середовищі ROS 2 (після `source /opt/ros/<distro>/setup.bash`) — локально або на
роботі через SSH. Нічого не встановлює. Обмін — JSON-рядки через stdin/stdout:
    запит   {"id": 7, "op": "graph", ...}
    відповідь {"id": 7, "ok": true, "result": ...} або {"id": 7, "ok": false, "error": "..."}
    подія   {"ev": "msg" | "stats" | "tf" | "image" | "proc" | "ready" | "fatal", ...}
Лише бібліотеки ROS 2 (rclpy, rosidl_runtime_py) і stdlib; numpy — необов'язково (зображення).
Сумісно з Foxy … Rolling (новіші API — через перевірку наявності)."""
import base64
import collections
import json
import math
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import traceback

OUT_LOCK = threading.Lock()
_stdout = sys.stdout
sys.stdout = sys.stderr          # випадкові print() з бібліотек не зіпсують протокол


def emit(obj):
    line = json.dumps(obj, ensure_ascii=False, default=_json_default, allow_nan=False)
    with OUT_LOCK:
        _stdout.write(line + "\n")
        _stdout.flush()


def _json_default(o):
    if isinstance(o, (bytes, bytearray)):
        return base64.b64encode(bytes(o)).decode()
    if hasattr(o, "tolist"):
        return o.tolist()
    return str(o)


def _clean(v):
    """NaN/Inf → рядок (JSON не має їх), рекурсивно."""
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return str(v)
        return v
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


try:
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy)
    from rclpy.serialization import deserialize_message
    from rosidl_runtime_py.convert import message_to_ordereddict
    from rosidl_runtime_py.set_message import set_message_fields
    from rosidl_runtime_py.utilities import get_message, get_service
except Exception as _e:                       # noqa: BLE001
    emit({"ev": "fatal", "error": f"ROS 2 Python не знайдено: {_e}. Перевірте source setup.bash і python3 "
                                  f"({sys.executable})"})
    sys.exit(2)

try:
    from rclpy.executors import MultiThreadedExecutor
except Exception:                              # noqa: BLE001
    MultiThreadedExecutor = None


def to_dict(msg, trunc=64):
    return _clean(json.loads(json.dumps(message_to_ordereddict(msg, truncate_length=trunc), default=_json_default)))


def _msg_type_str(t):
    return t if "/" in t and t.count("/") == 2 else t.replace("/", "/msg/", 1) if t.count("/") == 1 else t


class Rate:
    """Частота й пропускна здатність за ковзним вікном (як ros2 topic hz / bw)."""

    def __init__(self, window=200):
        self.t = collections.deque(maxlen=window)
        self.sz = collections.deque(maxlen=window)
        self.count = 0
        self.bytes = 0
        self.last = None

    def add(self, size, now=None):
        now = now or time.monotonic()
        self.t.append(now)
        self.sz.append(size)
        self.count += 1
        self.bytes += size
        self.last = now

    def snapshot(self):
        now = time.monotonic()
        t = [x for x in self.t if now - x < 10]
        n = len(t)
        hz = (n - 1) / (t[-1] - t[0]) if n >= 2 and t[-1] > t[0] else 0.0
        if self.last is not None and now - self.last > max(2.0, 3.0 / hz if hz else 2.0):
            hz = 0.0
        recent = [s for x, s in zip(self.t, self.sz) if now - x <= 1.0]
        gaps = [b - a for a, b in zip(t, t[1:])]
        return {"hz": round(hz, 3), "bw": sum(recent), "count": self.count, "bytes": self.bytes,
                "size": self.sz[-1] if self.sz else 0, "age": round(now - self.last, 3) if self.last else None,
                "jitter": round(max(gaps) - min(gaps), 4) if len(gaps) >= 2 else 0.0,
                "max_gap": round(max(gaps), 4) if gaps else 0.0}


class Agent:
    def __init__(self):
        rclpy.init(args=None)
        self.node = Node("edt_ros_agent", start_parameter_services=False)
        self.lock = threading.RLock()
        self.subs = {}       # id → dict
        self.pubs = {}       # id → dict
        self.procs = {}      # id → Popen
        self.tf = {}         # child → {...}
        self.tf_subs = []
        self.tf_last_emit = 0
        self.stopping = False
        if MultiThreadedExecutor is not None:
            self.exec = MultiThreadedExecutor(num_threads=4)
        else:
            from rclpy.executors import SingleThreadedExecutor
            self.exec = SingleThreadedExecutor()
        self.exec.add_node(self.node)
        self.spin_thread = threading.Thread(target=self._spin, daemon=True)
        self.spin_thread.start()
        self.stats_thread = threading.Thread(target=self._stats_loop, daemon=True)
        self.stats_thread.start()

    def _spin(self):
        while rclpy.ok() and not self.stopping:
            try:
                self.exec.spin_once(timeout_sec=0.1)
            except Exception:                  # noqa: BLE001
                if self.stopping:
                    break
                emit({"ev": "warn", "text": traceback.format_exc(limit=3)})

    def _stats_loop(self):
        while not self.stopping:
            time.sleep(1.0)
            with self.lock:
                stats = {sid: s["rate"].snapshot() for sid, s in self.subs.items() if not s.get("internal")}
            if stats:
                emit({"ev": "stats", "subs": stats})
            if self.tf_subs:
                self._emit_tf(force=True)
            self._poll_procs()

    # ------------------------------ граф ------------------------------
    def op_info(self, _a):
        import platform
        info = {"distro": os.environ.get("ROS_DISTRO", "?"), "domain": os.environ.get("ROS_DOMAIN_ID", "0"),
                "rmw": os.environ.get("RMW_IMPLEMENTATION", ""), "localhost_only": os.environ.get("ROS_LOCALHOST_ONLY", ""),
                "automatic_discovery": os.environ.get("ROS_AUTOMATIC_DISCOVERY_RANGE", ""),
                "python": sys.version.split()[0], "host": platform.node(), "pid": os.getpid()}
        try:
            from rclpy.utilities import get_rmw_implementation_identifier
            info["rmw"] = get_rmw_implementation_identifier()
        except Exception:                      # noqa: BLE001
            pass
        return info

    def op_graph(self, _a):
        n = self.node
        nodes = sorted(f"{ns.rstrip('/')}/{name}" for name, ns in n.get_node_names_and_namespaces())
        topics = []
        for name, types in sorted(n.get_topic_names_and_types()):
            pubs = n.count_publishers(name)
            subs = n.count_subscribers(name)
            topics.append({"name": name, "types": types, "pubs": pubs, "subs": subs})
        services = [{"name": name, "types": types} for name, types in sorted(n.get_service_names_and_types())]
        actions = sorted({t["name"].split("/_action/")[0] for t in topics if "/_action/" in t["name"]})
        me = "/edt_ros_agent"
        out = {"nodes": [x for x in nodes if x != me], "topics": topics, "services": services, "actions": actions,
               "time": time.time()}
        if _a.get("full"):
            edges = []          # (вузол, тема, "pub"|"sub")
            for name, ns in n.get_node_names_and_namespaces():
                full = f"{ns.rstrip('/')}/{name}"
                if full == me:
                    continue
                for kind, fn in (("pub", n.get_publisher_names_and_types_by_node),
                                 ("sub", n.get_subscriber_names_and_types_by_node)):
                    try:
                        for t, _types in fn(name, ns):
                            edges.append([full, t, kind])
                    except Exception:          # noqa: BLE001
                        pass
            out["edges"] = edges
        return out

    def op_node_info(self, a):
        full = a["node"]
        ns, _, name = full.rpartition("/")
        ns = ns or "/"
        n = self.node

        def conv(lst):
            return [{"name": x, "types": t} for x, t in sorted(lst)]
        out = {"node": full}
        for key, fn in (("publishers", n.get_publisher_names_and_types_by_node),
                        ("subscribers", n.get_subscriber_names_and_types_by_node),
                        ("services", n.get_service_names_and_types_by_node),
                        ("clients", n.get_client_names_and_types_by_node)):
            try:
                out[key] = conv(fn(name, ns))
            except Exception as e:             # noqa: BLE001
                out[key] = []
                out.setdefault("errors", []).append(f"{key}: {e}")
        return out

    def op_topic_info(self, a):
        topic = a["topic"]
        out = {"topic": topic, "publishers": [], "subscribers": []}
        for key, fn in (("publishers", self.node.get_publishers_info_by_topic),
                        ("subscribers", self.node.get_subscriptions_info_by_topic)):
            try:
                for i in fn(topic):
                    q = i.qos_profile
                    out[key].append({"node": f"{i.node_namespace.rstrip('/')}/{i.node_name}", "type": i.topic_type,
                                     "reliability": _enum_name(q.reliability), "durability": _enum_name(q.durability),
                                     "history": _enum_name(q.history), "depth": q.depth})
            except Exception as e:             # noqa: BLE001
                out.setdefault("errors", []).append(str(e))
        return out

    def op_interface(self, a):
        t = a["type"]
        kind = a.get("kind", "msg")
        if kind == "srv":
            cls = get_service(t)
            return {"type": t, "request": to_dict(cls.Request(), 16), "response": to_dict(cls.Response(), 16),
                    "request_fields": cls.Request.get_fields_and_field_types(),
                    "response_fields": cls.Response.get_fields_and_field_types()}
        cls = get_message(_msg_type_str(t))
        return {"type": t, "template": to_dict(cls(), 16), "fields": cls.get_fields_and_field_types()}

    # ------------------------------ підписки ------------------------------
    def _qos_for(self, topic, depth=10):
        rel, dur = ReliabilityPolicy.RELIABLE, DurabilityPolicy.VOLATILE
        try:
            infos = self.node.get_publishers_info_by_topic(topic)
            if infos:
                if any(i.qos_profile.reliability == ReliabilityPolicy.BEST_EFFORT for i in infos):
                    rel = ReliabilityPolicy.BEST_EFFORT
                if all(i.qos_profile.durability == DurabilityPolicy.TRANSIENT_LOCAL for i in infos):
                    dur = DurabilityPolicy.TRANSIENT_LOCAL
        except Exception:                      # noqa: BLE001
            pass
        return QoSProfile(history=HistoryPolicy.KEEP_LAST, depth=depth, reliability=rel, durability=dur)

    def _topic_type(self, topic, given=None):
        if given:
            return given
        for name, types in self.node.get_topic_names_and_types():
            if name == topic and types:
                return types[0]
        raise ValueError(f"тип теми {topic} невідомий (немає видавців) — вкажіть тип")

    def op_sub(self, a):
        topic = a["topic"]
        sid = str(a.get("sid") or f"s{len(self.subs) + 1}")
        mtype = self._topic_type(topic, a.get("type"))
        cls = get_message(_msg_type_str(mtype))
        max_hz = float(a.get("max_hz") or 20)
        mode = a.get("mode") or "msg"            # msg | stats | image
        st = {"topic": topic, "type": mtype, "cls": cls, "rate": Rate(), "max_hz": max_hz, "next": 0.0, "mode": mode,
              "trunc": int(a.get("trunc") or 64), "img_w": int(a.get("img_w") or 640)}

        def cb(raw, st=st, sid=sid):
            now = time.monotonic()
            st["rate"].add(len(raw), now)
            if st["mode"] == "stats" or now < st["next"]:
                return
            st["next"] = now + 1.0 / st["max_hz"] if st["max_hz"] > 0 else 0
            try:
                msg = deserialize_message(raw, st["cls"])
                if st["mode"] == "image":
                    ev = image_event(msg, st["img_w"])
                    ev.update(ev="image", sid=sid, topic=st["topic"], stats=st["rate"].snapshot())
                    emit(ev)
                    return
                data = to_dict(msg, st["trunc"])
                emit({"ev": "msg", "sid": sid, "topic": st["topic"], "type": st["type"], "t": time.time(),
                      "data": data, "stats": st["rate"].snapshot(), "delay": header_delay(msg)})
            except Exception as e:             # noqa: BLE001
                emit({"ev": "warn", "sid": sid, "text": f"{st['topic']}: {e}"})
        qos = self._qos_for(topic, int(a.get("depth") or 10))
        st["sub"] = self.node.create_subscription(cls, topic, cb, qos, raw=True)
        with self.lock:
            old = self.subs.pop(sid, None)
            if old:
                self.node.destroy_subscription(old["sub"])
            self.subs[sid] = st
        return {"sid": sid, "type": mtype, "reliability": _enum_name(qos.reliability),
                "durability": _enum_name(qos.durability)}

    def op_sub_set(self, a):
        with self.lock:
            st = self.subs.get(str(a["sid"]))
            if not st:
                raise KeyError(a["sid"])
            for k in ("max_hz", "mode", "trunc", "img_w"):
                if k in a:
                    st[k] = type(st[k])(a[k]) if k != "mode" else a[k]
        return True

    def op_unsub(self, a):
        with self.lock:
            st = self.subs.pop(str(a["sid"]), None)
        if st:
            self.node.destroy_subscription(st["sub"])
        return bool(st)

    def op_hz_all(self, a):
        """Частота/потік усіх (або вказаних) тем за duration секунд."""
        dur = min(10.0, float(a.get("duration") or 2.0))
        topics = a.get("topics") or [t for t, _ in self.node.get_topic_names_and_types()]
        meters, subs = {}, []
        for name, types in self.node.get_topic_names_and_types():
            if name not in topics or not types:
                continue
            try:
                cls = get_message(_msg_type_str(types[0]))
            except Exception:                  # noqa: BLE001
                continue
            r = meters[name] = Rate(window=2000)
            subs.append(self.node.create_subscription(cls, name, lambda raw, r=r: r.add(len(raw)),
                                                      self._qos_for(name), raw=True))
        time.sleep(dur)
        for s in subs:
            self.node.destroy_subscription(s)
        out = {}
        for name, r in meters.items():
            # вікно — від першого до останнього повідомлення: час на виявлення видавця не занижує частоту
            span = (r.t[-1] - r.t[0]) if r.count >= 2 else 0
            # «латч» (transient_local) віддає накопичене пачкою — це не частота
            hz = (r.count - 1) / span if span >= 0.25 and r.count >= 3 else 0.0
            out[name] = {"hz": round(hz, 2), "bw": round(r.bytes / (span + (1 / hz if hz else dur))) if r.count else 0,
                         "count": r.count, "size": r.sz[-1] if r.sz else 0}
        return out

    # ------------------------------ публікація ------------------------------
    def op_pub(self, a):
        topic, mtype = a["topic"], a["type"]
        pid = str(a.get("pid") or f"p{len(self.pubs) + 1}")
        cls = get_message(_msg_type_str(mtype))
        msg = cls()
        set_message_fields(msg, a.get("data") or {}, **_set_kw(a))
        rate = float(a.get("rate") or 0)
        qos = QoSProfile(depth=10)
        if a.get("latched"):
            qos.durability = DurabilityPolicy.TRANSIENT_LOCAL
        if a.get("best_effort"):
            qos.reliability = ReliabilityPolicy.BEST_EFFORT
        with self.lock:
            self._drop_pub(pid)
            pub = self.node.create_publisher(cls, topic, qos)
            entry = {"pub": pub, "msg": msg, "cls": cls, "topic": topic, "type": mtype, "count": 0, "timer": None,
                     "data": a.get("data") or {}, "kw": _set_kw(a)}
            self.pubs[pid] = entry

        def fire(entry=entry):
            m = entry["msg"]
            if entry["kw"].get("expand_header_auto") or entry["kw"].get("expand_time_now"):
                m = entry["cls"]()
                set_message_fields(m, entry["data"], **entry["kw"])
            entry["pub"].publish(m)
            entry["count"] += 1
        if rate > 0:
            entry["timer"] = self.node.create_timer(1.0 / rate, fire)
        else:
            n = max(1, int(a.get("times") or 1))
            # перша публікація — після того, як підписники встигли «побачити» видавця
            deadline = time.monotonic() + float(a.get("wait") or 0.5)
            while time.monotonic() < deadline and pub.get_subscription_count() == 0:
                time.sleep(0.02)
            for _ in range(n):
                fire()
        return {"pid": pid, "subscribers": pub.get_subscription_count(), "count": entry["count"]}

    def op_pub_update(self, a):
        with self.lock:
            e = self.pubs.get(str(a["pid"]))
            if not e:
                raise KeyError(a["pid"])
            m = e["cls"]()
            set_message_fields(m, a.get("data") or {}, **e["kw"])
            e["msg"], e["data"] = m, a.get("data") or {}
        return True

    def _drop_pub(self, pid):
        e = self.pubs.pop(pid, None)
        if e:
            if e["timer"] is not None:
                self.node.destroy_timer(e["timer"])
            self.node.destroy_publisher(e["pub"])
        return e

    def op_unpub(self, a):
        with self.lock:
            e = self._drop_pub(str(a["pid"]))
        return {"count": e["count"]} if e else None

    def op_pubs(self, _a):
        with self.lock:
            return {pid: {"topic": e["topic"], "type": e["type"], "count": e["count"],
                          "subscribers": e["pub"].get_subscription_count()} for pid, e in self.pubs.items()}

    # ------------------------------ сервіси ------------------------------
    def _wait_future(self, fut, timeout):
        ev = threading.Event()
        fut.add_done_callback(lambda _f: ev.set())
        if not ev.wait(timeout):
            fut.cancel()
            raise TimeoutError(f"немає відповіді за {timeout:g} с")
        return fut.result()

    def _client(self, srv_type, name, timeout):
        cls = get_service(srv_type)
        cli = self.node.create_client(cls, name)
        if not cli.wait_for_service(timeout_sec=timeout):
            self.node.destroy_client(cli)
            raise TimeoutError(f"сервіс {name} недоступний")
        return cls, cli

    def op_call(self, a):
        name = a["service"]
        stype = a.get("type")
        if not stype:
            for n, types in self.node.get_service_names_and_types():
                if n == name and types:
                    stype = types[0]
        if not stype:
            raise ValueError(f"тип сервісу {name} невідомий")
        timeout = float(a.get("timeout") or 5)
        cls, cli = self._client(stype, name, timeout)
        try:
            req = cls.Request()
            set_message_fields(req, a.get("request") or {})
            t0 = time.monotonic()
            res = self._wait_future(cli.call_async(req), timeout)
            return {"response": to_dict(res, 256), "ms": round((time.monotonic() - t0) * 1000, 1), "type": stype}
        finally:
            self.node.destroy_client(cli)

    # ------------------------------ параметри ------------------------------
    def op_params(self, a):
        node = a["node"].rstrip("/")
        timeout = float(a.get("timeout") or 3)
        _, lc = self._client("rcl_interfaces/srv/ListParameters", f"{node}/list_parameters", timeout)
        try:
            from rcl_interfaces.srv import ListParameters
            req = ListParameters.Request()
            names = list(self._wait_future(lc.call_async(req), timeout).result.names)
        finally:
            self.node.destroy_client(lc)
        names.sort()
        out = []
        if names:
            from rcl_interfaces.srv import DescribeParameters, GetParameters
            _, gc = self._client("rcl_interfaces/srv/GetParameters", f"{node}/get_parameters", timeout)
            try:
                vals = self._wait_future(gc.call_async(GetParameters.Request(names=names)), timeout).values
            finally:
                self.node.destroy_client(gc)
            descr = {}
            try:
                _, dc = self._client("rcl_interfaces/srv/DescribeParameters", f"{node}/describe_parameters", timeout)
                try:
                    for d in self._wait_future(dc.call_async(DescribeParameters.Request(names=names)), timeout).descriptors:
                        descr[d.name] = {"description": d.description, "read_only": d.read_only,
                                         "constraints": d.additional_constraints,
                                         "range": _range(d)}
                finally:
                    self.node.destroy_client(dc)
            except Exception:                  # noqa: BLE001
                pass
            for n, v in zip(names, vals):
                typ, val = param_value(v)
                out.append(dict({"name": n, "type": typ, "value": val}, **descr.get(n, {})))
        return {"node": node, "params": out}

    def op_set_param(self, a):
        from rcl_interfaces.msg import Parameter
        from rcl_interfaces.srv import SetParameters
        node = a["node"].rstrip("/")
        timeout = float(a.get("timeout") or 3)
        p = Parameter(name=a["name"], value=make_param_value(a.get("type"), a.get("value")))
        _, sc = self._client("rcl_interfaces/srv/SetParameters", f"{node}/set_parameters", timeout)
        try:
            r = self._wait_future(sc.call_async(SetParameters.Request(parameters=[p])), timeout).results[0]
        finally:
            self.node.destroy_client(sc)
        if not r.successful:
            raise ValueError(r.reason or "параметр не прийнято")
        return True

    # ------------------------------ TF ------------------------------
    def op_tf(self, a):
        on = bool(a.get("on", True))
        with self.lock:
            for s in self.tf_subs:
                self.node.destroy_subscription(s)
            self.tf_subs = []
            self.tf = {} if a.get("reset") else self.tf
            if not on:
                return False
            try:
                from tf2_msgs.msg import TFMessage
            except Exception as e:             # noqa: BLE001
                raise RuntimeError(f"tf2_msgs недоступний: {e}")
            static_qos = QoSProfile(depth=100, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                                    reliability=ReliabilityPolicy.RELIABLE)
            self.tf_subs.append(self.node.create_subscription(TFMessage, "/tf", lambda m: self._on_tf(m, False), 100))
            self.tf_subs.append(self.node.create_subscription(TFMessage, "/tf_static", lambda m: self._on_tf(m, True),
                                                              static_qos))
        return True

    def _on_tf(self, msg, static):
        now = time.monotonic()
        with self.lock:
            for t in msg.transforms:
                ch = t.child_frame_id.lstrip("/")
                e = self.tf.get(ch)
                if e is None:
                    e = self.tf[ch] = {"rate": Rate(50)}
                e["rate"].add(0, now)
                tr, rot = t.transform.translation, t.transform.rotation
                e.update(parent=t.header.frame_id.lstrip("/"), static=static, xyz=[tr.x, tr.y, tr.z],
                         q=[rot.x, rot.y, rot.z, rot.w], stamp=t.header.stamp.sec + t.header.stamp.nanosec * 1e-9)
        self._emit_tf()

    def _emit_tf(self, force=False):
        now = time.monotonic()
        if not force and now - self.tf_last_emit < 0.5:
            return
        self.tf_last_emit = now
        with self.lock:
            frames = []
            for ch, e in self.tf.items():
                s = e["rate"].snapshot()
                frames.append({"child": ch, "parent": e["parent"], "static": e["static"], "xyz": e["xyz"], "q": e["q"],
                               "rpy": quat_to_rpy(e["q"]), "hz": s["hz"], "age": s["age"], "stamp": e["stamp"]})
        emit({"ev": "tf", "frames": _clean(frames)})

    # ------------------------------ процеси (bag, doctor, будь-які ros2 …) ------------------------------
    def op_run(self, a):
        """Запустити команду ros2 у фоні; рядки виводу — події proc."""
        rid = str(a.get("rid") or f"r{len(self.procs) + 1}")
        cmd = a["cmd"]
        args = cmd if isinstance(cmd, list) else shlex.split(cmd)
        args = [os.path.expanduser(x) if isinstance(x, str) and x.startswith("~") else str(x) for x in args]
        if args and args[0] != "ros2" and not a.get("any"):
            raise ValueError("дозволено лише команди ros2 …")
        cwd = os.path.expanduser(a.get("cwd") or "~")
        p = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             text=True, bufsize=1, start_new_session=True)
        self.procs[rid] = p

        def pump(p=p, rid=rid):
            for line in p.stdout:
                emit({"ev": "proc", "rid": rid, "line": line.rstrip("\n")})
            code = p.wait()
            emit({"ev": "proc", "rid": rid, "exit": code})
        threading.Thread(target=pump, daemon=True).start()
        return {"rid": rid, "pid": p.pid, "cwd": cwd}

    def op_stop(self, a):
        p = self.procs.get(str(a["rid"]))
        if not p or p.poll() is not None:
            return False
        try:
            os.killpg(p.pid, signal.SIGINT)      # ros2 bag record коректно закриває файл лише після SIGINT
        except Exception:                      # noqa: BLE001
            p.send_signal(signal.SIGINT)
        try:
            p.wait(float(a.get("timeout") or 8))
        except subprocess.TimeoutExpired:
            p.kill()
        return True

    def _poll_procs(self):
        for rid, p in list(self.procs.items()):
            if p.poll() is not None:
                self.procs.pop(rid, None)

    def op_ls(self, a):
        path = os.path.expanduser(a.get("path") or "~")
        out = []
        for n in sorted(os.listdir(path))[:500]:
            fp = os.path.join(path, n)
            out.append({"name": n, "dir": os.path.isdir(fp),
                        "bag": os.path.isdir(fp) and os.path.exists(os.path.join(fp, "metadata.yaml"))})
        return {"path": path, "items": out}

    # ------------------------------ цикл ------------------------------
    def handle(self, req):
        rid = req.get("id")
        op = req.get("op", "")
        fn = getattr(self, "op_" + op, None)
        try:
            if fn is None:
                raise ValueError(f"невідома операція {op}")
            res = fn(req)
            if rid is not None:
                emit({"id": rid, "ok": True, "result": _clean(res)})
        except Exception as e:                 # noqa: BLE001
            if rid is not None:
                emit({"id": rid, "ok": False, "error": f"{type(e).__name__}: {e}"})

    def shutdown(self):
        self.stopping = True
        for rid in list(self.procs):
            try:
                self.op_stop({"rid": rid, "timeout": 3})
            except Exception:                  # noqa: BLE001
                pass
        try:
            self.exec.shutdown(timeout_sec=1)
        except Exception:                      # noqa: BLE001
            pass
        try:
            self.node.destroy_node()
            rclpy.shutdown()
        except Exception:                      # noqa: BLE001
            pass


# ------------------------------ допоміжне ------------------------------
SLOW_OPS = {"call", "params", "set_param", "hz_all", "pub", "stop"}


def _set_kw(a):
    kw = {}
    if a.get("auto_header"):
        kw["expand_header_auto"] = True
        kw["expand_time_now"] = True
    return kw


def _enum_name(v):
    n = getattr(v, "name", None)
    return (n or str(v)).lower().replace("reliabilitypolicy.", "").replace("durabilitypolicy.", "")


def _range(d):
    for r in list(getattr(d, "floating_point_range", []) or []) + list(getattr(d, "integer_range", []) or []):
        return [r.from_value, r.to_value, r.step]
    return None


PARAM_TYPES = {1: "bool", 2: "int", 3: "double", 4: "string", 5: "byte_array", 6: "bool_array", 7: "int_array",
               8: "double_array", 9: "string_array"}


def param_value(v):
    t = PARAM_TYPES.get(v.type, "not_set")
    val = {"bool": v.bool_value, "int": v.integer_value, "double": v.double_value, "string": v.string_value,
           "byte_array": list(v.byte_array_value), "bool_array": list(v.bool_array_value),
           "int_array": list(v.integer_array_value), "double_array": list(v.double_array_value),
           "string_array": list(v.string_array_value)}.get(t)
    return t, val


def make_param_value(typ, value):
    from rcl_interfaces.msg import ParameterValue
    pv = ParameterValue()
    if isinstance(value, str) and typ not in ("string", None):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if typ is None:
        typ = "bool" if isinstance(value, bool) else "int" if isinstance(value, int) else \
            "double" if isinstance(value, float) else "string"
    code = {v: k for k, v in PARAM_TYPES.items()}.get(typ)
    if code is None:
        raise ValueError(f"тип параметра {typ}?")
    pv.type = code
    if typ == "bool":
        pv.bool_value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
    elif typ == "int":
        pv.integer_value = int(value)
    elif typ == "double":
        pv.double_value = float(value)
    elif typ == "string":
        pv.string_value = str(value)
    else:
        seq = value if isinstance(value, list) else [x.strip() for x in str(value).strip("[]").split(",") if x.strip()]
        if typ == "byte_array":
            pv.byte_array_value = [bytes([int(x)]) for x in seq]
        elif typ == "bool_array":
            pv.bool_array_value = [x if isinstance(x, bool) else str(x).lower() in ("1", "true") for x in seq]
        elif typ == "int_array":
            pv.integer_array_value = [int(x) for x in seq]
        elif typ == "double_array":
            pv.double_array_value = [float(x) for x in seq]
        else:
            pv.string_array_value = [str(x) for x in seq]
    return pv


def quat_to_rpy(q):
    x, y, z, w = q
    r = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    s = 2 * (w * y - z * x)
    p = math.copysign(math.pi / 2, s) if abs(s) >= 1 else math.asin(s)
    yw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    return [math.degrees(r), math.degrees(p), math.degrees(yw)]


def header_delay(msg):
    h = getattr(msg, "header", None)
    st = getattr(h, "stamp", None)
    if st is None or not (st.sec or st.nanosec):
        return None
    return round(time.time() - (st.sec + st.nanosec * 1e-9), 4)


def image_event(msg, max_w=640):
    """sensor_msgs/Image | CompressedImage → зменшене зображення для показу."""
    if hasattr(msg, "format") and not hasattr(msg, "encoding"):       # CompressedImage
        return {"kind": "compressed", "format": msg.format, "data": base64.b64encode(bytes(msg.data)).decode()}
    w, h, enc, step = msg.width, msg.height, msg.encoding.lower(), msg.step
    data = bytes(msg.data)
    k = max(1, int(math.ceil(w / float(max_w))))
    out = {"kind": "raw", "encoding": enc, "src_w": w, "src_h": h}
    try:
        import numpy as np
        if enc in ("rgb8", "bgr8", "rgba8", "bgra8"):
            ch = 4 if "a" in enc else 3
            a = np.frombuffer(data, np.uint8).reshape(h, step)[:, :w * ch].reshape(h, w, ch)[::k, ::k, :3]
            if enc.startswith("bgr"):
                a = a[:, :, ::-1]
            fmt = "rgb8"
        elif enc in ("mono8", "8uc1"):
            a = np.frombuffer(data, np.uint8).reshape(h, step)[:, :w][::k, ::k]
            fmt = "gray8"
        elif enc in ("mono16", "16uc1"):
            dt = ">u2" if msg.is_bigendian else "<u2"
            a = np.frombuffer(data, dt).reshape(h, step // 2)[:, :w][::k, ::k].astype(np.float32)
            a = _norm8(np, a)
            fmt = "gray8"
        elif enc in ("32fc1",):
            a = np.frombuffer(data, np.float32).reshape(h, step // 4)[:, :w][::k, ::k]
            a = _norm8(np, np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0))
            fmt = "gray8"
        else:
            return dict(out, error=f"кодування {enc} не підтримується")
        a = np.ascontiguousarray(a)
        out.update(fmt=fmt, w=int(a.shape[1]), h=int(a.shape[0]), data=base64.b64encode(a.tobytes()).decode())
        return out
    except ImportError:
        if enc not in ("rgb8", "bgr8", "mono8"):
            return dict(out, error="потрібен numpy")
        ch = 1 if enc == "mono8" else 3
        rows = []
        for y in range(0, h, k):
            row = data[y * step:y * step + w * ch]
            if ch == 1:
                rows.append(row[::k])
            else:
                px = bytearray()
                for x in range(0, w, k):
                    p = row[x * 3:x * 3 + 3]
                    px += p[::-1] if enc == "bgr8" else p
                rows.append(bytes(px))
        ow = len(range(0, w, k))
        out.update(fmt="gray8" if ch == 1 else "rgb8", w=ow, h=len(rows), data=base64.b64encode(b"".join(rows)).decode())
        return out


def _norm8(np, a):
    lo, hi = float(a.min()), float(a.max())
    if hi <= lo:
        return np.zeros(a.shape, np.uint8)
    return ((a - lo) * (255.0 / (hi - lo))).astype(np.uint8)


def main():
    try:
        agent = Agent()
    except Exception as e:                     # noqa: BLE001
        emit({"ev": "fatal", "error": f"rclpy.init: {e}"})
        return 2
    emit(dict({"ev": "ready"}, **agent.op_info({})))
    pool = []

    def worker(req):
        agent.handle(req)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError:
                emit({"ev": "warn", "text": "bad json"})
                continue
            if req.get("op") == "quit":
                break
            if req.get("op") in SLOW_OPS:          # повільні операції не блокують решту
                t = threading.Thread(target=worker, args=(req,), daemon=True)
                t.start()
                pool = [x for x in pool if x.is_alive()] + [t]
            else:
                agent.handle(req)
    except KeyboardInterrupt:
        pass
    finally:
        agent.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
