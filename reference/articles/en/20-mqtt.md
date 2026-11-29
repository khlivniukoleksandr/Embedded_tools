# MQTT: topics, QoS, retain, security
<!-- category: Protocols; tags: mqtt mosquitto broker topic qos retain lwt will tls 1883 8883 home assistant; summary: How MQTT works, how to name topics, what QoS, retain and last will mean, mosquitto commands and securing the broker. -->

## How it works
Devices don't talk to each other directly: they **publish** messages to a topic on a **broker**, and everyone **subscribed** to that topic gets a copy.
Ports: **1883** — plain TCP, **8883** — TLS, WebSocket — depends on the broker (often 9001 or 8083).

## Topics
- Hierarchy with `/`: `home/kitchen/temp`.
- `+` matches exactly one level: `home/+/temp`; `#` matches everything below: `home/#`.
- Don't start with `/`, avoid spaces, keep one letter case.
- `$SYS/#` — broker statistics.

A handy scheme: `<project>/<device>/<quantity>`, commands in `…/set`, availability in `…/status`.

## QoS
| QoS | Guarantee | When |
|---|---|---|
| 0 | at most once | frequently updated telemetry |
| 1 | at least once (duplicates possible) | commands, events |
| 2 | exactly once | rarely needed, slowest |

## Retain, Last Will, keepalive
- **retain** — the broker keeps the last message of a topic and sends it to every new subscriber right away (relay state, settings). Clear it by publishing an empty retained message.
- **Last Will (LWT)** — a message the broker publishes on the client's behalf if it disappears without a DISCONNECT. The classic: will `dev/status = offline` (retained), and `online` right after connecting.
- **keepalive** — how often the client pings the broker; after 1.5 × keepalive of silence the broker considers it gone and publishes the will.

## mosquitto commands
```
mosquitto_sub -h <broker> -t 'home/#' -v
mosquitto_pub -h <broker> -t home/led/set -m ON
mosquitto_pub -h <broker> -t home/led/state -m ON -r
mosquitto_pub -h <broker> -t home/led/state -n -r
mosquitto_sub -h <broker> -t '$SYS/broker/clients/connected' -C 1
mosquitto_sub -h <broker> -p 8883 --cafile ca.crt -u <user> -P <password> -t 'home/#'
```
`-r` — retain, `-n -r` — clear a retained message, `-C 1` — exit after the first message.

## Payloads
- Simple values as text (`23.4`), compound ones as JSON: `{"t":23.4,"h":51}`.
- **Home Assistant MQTT Discovery**: the entity config goes to `homeassistant/<component>/<id>/config` (retained), the state to your own topic.

## Security
A broker without a password lets anyone on the network control your devices. Mosquitto 2.x without a config listens on localhost only.
```
sudo mosquitto_passwd -c /etc/mosquitto/passwd <user>
sudo tee /etc/mosquitto/conf.d/local.conf >/dev/null <<'EOF2'
listener 1883
password_file /etc/mosquitto/passwd
allow_anonymous false
EOF2
sudo systemctl restart mosquitto
```

> [!DANGER]
> Never expose port 1883 to the internet. For outside access use only TLS (8883) with passwords, or a VPN.

> [!TIP]
> The "IoT & network" section has a built-in broker and a client with charts — you can test a device without installing mosquitto.
