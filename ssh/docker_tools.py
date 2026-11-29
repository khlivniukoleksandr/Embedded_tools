"""Docker на віддаленій машині: команди й розбір виводу `docker … --format '{{json .}}'` (без Qt)."""
import json
import re
import shlex

FMT = "'{{json .}}'"
SEP = "###EDT-SEP###"

# одна команда — увесь стан: версія/доступ, контейнери, статистика (лише для запущених)
PROBE = ("if ! command -v docker >/dev/null 2>&1; then echo '@nodocker'; exit 0; fi; "
         "docker version --format '@version={{.Server.Version}}' 2>&1 | head -3")
LIST = (f"docker ps -a --no-trunc --format {FMT} 2>&1; echo '{SEP}'; "
        f"docker stats --no-stream --no-trunc --format {FMT} 2>/dev/null")
IMAGES = f"docker images --format {FMT} 2>&1; echo '{SEP}'; docker system df 2>/dev/null"

COMPOSE_PROJECT = "com.docker.compose.project"
COMPOSE_DIR = "com.docker.compose.project.working_dir"
COMPOSE_SERVICE = "com.docker.compose.service"

ACTIONS = {"start", "stop", "restart", "pause", "unpause", "kill"}


def probe_state(out):
    """→ ('missing'|'denied'|'down'|'ok', версія, текст помилки)."""
    if "@nodocker" in out:
        return "missing", "", ""
    m = re.search(r"@version=(\S+)", out)
    if m and m.group(1) not in ("", "<no"):
        return "ok", m.group(1), ""
    low = out.lower()
    if "permission denied" in low and "docker" in low:
        return "denied", "", out.strip()
    if "cannot connect to the docker daemon" in low or "is the docker daemon running" in low:
        return "down", "", out.strip()
    return "down", "", out.strip()


def _json_lines(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def parse_labels(s):
    """'a=1,b=2' → dict. Значення можуть містити коми (шляхи) — ключі завжди без пробілів і з '='."""
    if isinstance(s, dict):
        return s
    labels = {}
    for part in re.split(r",(?=[\w.\-/]+=)", s or ""):
        if "=" in part:
            k, v = part.split("=", 1)
            labels[k.strip()] = v
    return labels


class Container:
    def __init__(self, d):
        self.id = d.get("ID", "")
        self.name = (d.get("Names") or "").split(",")[0]
        self.image = d.get("Image", "")
        self.state = (d.get("State") or "").lower()
        self.status = d.get("Status", "")
        self.ports = d.get("Ports", "")
        self.created = d.get("CreatedAt", "")
        self.running_for = d.get("RunningFor", "")
        self.labels = parse_labels(d.get("Labels", ""))
        self.cpu = self.mem = self.mem_perc = self.net = ""
        if not self.state:          # старі docker без .State
            st = self.status.lower()
            self.state = ("running" if st.startswith("up") and "paused" not in st else
                          "paused" if "paused" in st else "restarting" if "restarting" in st else
                          "exited" if st.startswith("exited") else "created")

    @property
    def project(self):
        return self.labels.get(COMPOSE_PROJECT, "")

    @property
    def project_dir(self):
        return self.labels.get(COMPOSE_DIR, "")

    @property
    def service(self):
        return self.labels.get(COMPOSE_SERVICE, "")

    @property
    def unhealthy(self):
        return "(unhealthy)" in self.status

    @property
    def exit_code(self):
        m = re.search(r"Exited \((-?\d+)\)", self.status)
        return int(m.group(1)) if m else None

    @property
    def problem(self):
        """Контейнер, на який варто звернути увагу."""
        return (self.state == "restarting" or self.unhealthy or
                (self.state == "exited" and self.exit_code not in (None, 0)) or self.state == "dead")

    def web_ports(self):
        """[(host_port, container_port)] опублікованих TCP-портів."""
        res = []
        for m in re.finditer(r"(?:[\d.]+|\[::\]|::):(\d+)->(\d+)/tcp", self.ports or ""):
            item = (int(m.group(1)), int(m.group(2)))
            if item not in res:
                res.append(item)
        return res


def parse_list(out):
    """Вивід LIST → ([Container], текст помилки)."""
    ps, _, stats = out.partition(SEP)
    rows = _json_lines(ps)
    err = "" if rows else "\n".join(l for l in ps.splitlines() if l.strip() and not l.startswith("{"))
    conts = [Container(d) for d in rows]
    by = {}
    for c in conts:
        by[c.id[:12]] = c
        by[c.name] = c
    for s in _json_lines(stats):
        c = by.get((s.get("ID") or "")[:12]) or by.get(s.get("Name") or s.get("Container") or "")
        if c:
            c.cpu = s.get("CPUPerc", "")
            c.mem = s.get("MemUsage", "")
            c.mem_perc = s.get("MemPerc", "")
            c.net = s.get("NetIO", "")
    return conts, err.strip()


def parse_images(out):
    imgs, _, df = out.partition(SEP)
    rows = []
    for d in _json_lines(imgs):
        rows.append({"repo": d.get("Repository", ""), "tag": d.get("Tag", ""), "id": d.get("ID", ""),
                     "size": d.get("Size", ""), "created": d.get("CreatedSince", "") or d.get("CreatedAt", ""),
                     "dangling": d.get("Repository") == "<none>"})
    return rows, df.strip()


def percent(s):
    try:
        return float((s or "").strip().rstrip("%"))
    except ValueError:
        return None


def projects(conts):
    """{проєкт: [контейнери]} для docker compose."""
    out = {}
    for c in conts:
        if c.project:
            out.setdefault(c.project, []).append(c)
    return out


# ------------------------------------------------------------------ команди
def q(s):
    return shlex.quote(s)


def action_cmd(action, name):
    if action not in ACTIONS:
        raise ValueError(action)
    return f"docker {action} {q(name)}"


def remove_cmd(name, force=False, volumes=False):
    return "docker rm " + ("-f " if force else "") + ("-v " if volumes else "") + q(name)


def logs_cmd(name, tail=300, timestamps=True, follow=True):
    return (f"docker logs {'-f ' if follow else ''}--tail {int(tail)} {'--timestamps ' if timestamps else ''}"
            f"{q(name)} 2>&1")


def inspect_cmd(name):
    return f"docker inspect {q(name)}"


def exec_shell_cmd(name, sudo=False):
    """Інтерактивна оболонка в контейнері (для терміналу): bash, якщо є, інакше sh."""
    pre = "sudo " if sudo else ""
    return f"{pre}docker exec -it {q(name)} sh -c 'command -v bash >/dev/null && exec bash || exec sh'"


def compose_cmd(project_dir, action):
    """docker compose (v2) або docker-compose (v1) у теці проєкту."""
    acts = {"up": "$DC up -d", "down": "$DC down", "restart": "$DC restart", "pull": "$DC pull",
            "update": "$DC pull && $DC up -d", "ps": "$DC ps"}
    if action not in acts:
        raise ValueError(action)
    body = acts[action]
    return (f"cd {q(project_dir)} && if docker compose version >/dev/null 2>&1; then DC='docker compose'; "
            f"else DC='docker-compose'; fi && {body} 2>&1")


def pull_cmd(image):
    return f"docker pull {q(image)} 2>&1"


def rmi_cmd(image_id, force=False):
    return f"docker rmi {'-f ' if force else ''}{q(image_id)} 2>&1"


PRUNE_CMD = "docker image prune -f 2>&1; docker container prune -f 2>&1"


def run_cmd(image, name="", ports="", env="", volumes="", restart="unless-stopped", extra=""):
    """docker run -d з простої форми. ports/env/volumes — по одному на рядок або через кому."""
    parts = ["docker run -d"]
    if name:
        parts.append(f"--name {q(name)}")
    if restart:
        parts.append(f"--restart {q(restart)}")
    for p in re.split(r"[,\n]+", ports or ""):
        if p.strip():
            parts.append(f"-p {q(p.strip())}")
    for e in re.split(r"\n+", env or ""):
        if e.strip():
            parts.append(f"-e {q(e.strip())}")
    for v in re.split(r"[,\n]+", volumes or ""):
        if v.strip():
            parts.append(f"-v {q(v.strip())}")
    if extra.strip():
        parts.append(extra.strip())
    parts.append(q(image.strip()))
    return " ".join(parts) + " 2>&1"


def with_sudo(cmd):
    """Обгорнути складну команду для sudo: усе виконується одним sh -c під root."""
    return "sh -c " + q(cmd)
