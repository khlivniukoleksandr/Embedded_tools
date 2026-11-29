# MQTT: топіки, QoS, retain, безпека
<!-- category: Протоколи; tags: mqtt mosquitto broker брокер topic топік qos retain lwt will tls 1883 8883 home assistant; summary: Як влаштований MQTT, як іменувати топіки, що таке QoS, retain і last will, команди mosquitto й захист брокера. -->

## Як це працює
Пристрої не спілкуються напряму: вони **публікують** повідомлення в топік на **брокері**, а всі, хто **підписався** на цей топік, отримують копію.
Порти: **1883** — звичайний TCP, **8883** — TLS, WebSocket — залежно від брокера (часто 9001 або 8083).

## Топіки
- Ієрархія через `/`: `home/kitchen/temp`.
- `+` — рівно один рівень: `home/+/temp`; `#` — усе нижче: `home/#`.
- Не починайте з `/`, не використовуйте пробіли, тримайте один регістр літер.
- `$SYS/#` — службова статистика брокера.

Зручна схема: `<проєкт>/<пристрій>/<величина>`, команди — у `…/set`, стан доступності — у `…/status`.

## QoS
| QoS | Гарантія | Коли |
|---|---|---|
| 0 | не більше одного разу | телеметрія, що часто оновлюється |
| 1 | хоча б один раз (можливі дублі) | команди, події |
| 2 | рівно один раз | рідко потрібен, найповільніший |

## Retain, Last Will, keepalive
- **retain** — брокер зберігає останнє повідомлення топіку й одразу віддає його новому підписнику (стан реле, налаштування). Видалити — опублікувати порожнє повідомлення з retain.
- **Last Will (LWT)** — повідомлення, яке брокер опублікує замість клієнта, якщо той зник без DISCONNECT. Класика: will `dev/status = offline` (retain), а одразу після підключення — `online`.
- **keepalive** — як часто клієнт пінгує брокер; після 1,5 × keepalive тиші брокер вважає клієнта відключеним і публікує will.

## Команди mosquitto
```
mosquitto_sub -h <broker> -t 'home/#' -v
mosquitto_pub -h <broker> -t home/led/set -m ON
mosquitto_pub -h <broker> -t home/led/state -m ON -r
mosquitto_pub -h <broker> -t home/led/state -n -r
mosquitto_sub -h <broker> -t '$SYS/broker/clients/connected' -C 1
mosquitto_sub -h <broker> -p 8883 --cafile ca.crt -u <user> -P <password> -t 'home/#'
```
`-r` — retain, `-n -r` — видалити retain, `-C 1` — вийти після першого повідомлення.

## Формат даних
- Прості значення — текстом (`23.4`), складені — JSON: `{"t":23.4,"h":51}`.
- **Home Assistant MQTT Discovery**: конфігурація сутності — у `homeassistant/<component>/<id>/config` (з retain), стан — у вашому топіку.

## Безпека
Брокер без пароля в мережі — будь-хто може керувати вашими пристроями. Mosquitto 2.x без конфігурації слухає лише localhost.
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
> Ніколи не відкривайте порт 1883 в інтернет. Для доступу ззовні — лише TLS (8883) з паролями або VPN.

> [!TIP]
> Розділ «IoT і мережа» має вбудований брокер і клієнт із графіками — перевірити пристрій можна без встановлення mosquitto.
