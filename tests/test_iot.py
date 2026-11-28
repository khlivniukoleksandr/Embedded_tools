import socket
import threading
import time

import pytest

from iot.mqtt_broker import MqttBroker, topic_matches

mqtt = pytest.importorskip("paho.mqtt.client")


@pytest.mark.parametrize("flt, topic, ok", [
    ("a/+/c", "a/b/c", True), ("a/#", "a/b/c", True), ("a/#", "a", True), ("+/b", "a/b/c", False),
    ("#", "$SYS/x", False), ("a/b", "a/b", True), ("a/b", "a/c", False),
])
def test_topic_matching(flt, topic, ok):
    assert topic_matches(flt, topic) is ok


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_broker_pubsub_and_retain():
    port = _free_port()
    br = MqttBroker(port=port, host="127.0.0.1")
    br.start()
    try:
        pub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="pub", protocol=mqtt.MQTTv311)
        pub.connect("127.0.0.1", port)
        pub.loop_start()
        pub.publish("home/temp", "21.5", retain=True).wait_for_publish(3)
        got = []
        ev = threading.Event()

        def on_msg(_c, _u, m):
            got.append((m.topic, m.payload, m.retain))
            if len(got) >= 2:
                ev.set()
        sub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="sub", protocol=mqtt.MQTTv311)
        sub.on_message = on_msg
        sub.connect("127.0.0.1", port)
        sub.loop_start()
        sub.subscribe("home/#")
        time.sleep(0.5)
        pub.publish("home/hum", "40")
        assert ev.wait(5), got
        assert ("home/temp", b"21.5", True) in got
        assert ("home/hum", b"40", False) in got
        for c in (pub, sub):
            c.disconnect()
            c.loop_stop()
    finally:
        br.stop()
