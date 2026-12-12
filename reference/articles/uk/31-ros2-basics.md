# ROS 2: вузли, теми, сервіси, actions, параметри
<!-- category: ROS 2; tags: ros2 ros node вузол topic тема publisher subscriber service сервіс action параметр parameter ros2 cli rclpy rclcpp interface msg srv; summary: Основні поняття ROS 2 — граф вузлів, теми, сервіси, actions і параметри — і команди ros2 для кожного з них. -->

ROS 2 — не операційна система, а набір бібліотек і інструментів: програма робота ділиться на **вузли** (nodes), що обмінюються повідомленнями через спільний **граф**. Вузли можуть бути в одному процесі, на різних комп'ютерах чи на мікроконтролері (micro-ROS) — для графа це однаково.

## Чотири способи спілкування
| Механізм | Модель | Коли |
|---|---|---|
| **Тема** (topic) | видавець → будь-яка кількість підписників, без відповіді | потоки даних: лідар, одометрія, камера, `/cmd_vel` |
| **Сервіс** (service) | запит → одна відповідь | короткі дії: «скинь одометрію», «дай карту» |
| **Action** | ціль → зворотний зв'язок → результат, можна скасувати | довгі задачі: «їдь у точку», «маніпулятор у позу» |
| **Параметр** | налаштування вузла (ключ → значення) | швидкості, імена кадрів, пороги; змінюються «на льоту» |

Тип кожного повідомлення описано в `.msg`, `.srv` або `.action` (наприклад, `geometry_msgs/msg/Twist`). Подивитися поля: `ros2 interface show geometry_msgs/msg/Twist`.

## Команди, які знадобляться щодня
```bash
source /opt/ros/jazzy/setup.bash          # у кожному новому терміналі
ros2 node list
ros2 node info /turtlesim
ros2 topic list -t                        # з типами
ros2 topic echo /odom --once
ros2 topic hz /scan                       # реальна частота
ros2 topic pub -r 10 /cmd_vel geometry_msgs/msg/Twist "{linear: {x: 0.2}}"
ros2 service call /reset std_srvs/srv/Empty
ros2 action send_goal /fibonacci action_tutorials_interfaces/action/Fibonacci "{order: 5}" --feedback
ros2 param list /turtlesim
ros2 param set /turtlesim background_r 200
ros2 doctor --report                      # швидка перевірка середовища
```
Усе це є і в розділі **ROS 2** цієї програми: граф, перегляд тем і графіки, публікація, сервіси, actions і параметри — локально або на роботі по SSH.

## Мінімальний вузол на Python
```python
import rclpy
from rclpy.node import Node
from std_msgs.msg import String

class Talker(Node):
    def __init__(self):
        super().__init__("talker")
        self.pub = self.create_publisher(String, "chatter", 10)   # 10 — глибина черги (QoS)
        self.create_timer(0.5, self.tick)
        self.n = 0

    def tick(self):
        self.n += 1
        self.pub.publish(String(data=f"hello {self.n}"))

rclpy.init()
rclpy.spin(Talker())
```
Підписник так само: `self.create_subscription(String, "chatter", self.cb, 10)`. Колбеки виконує **executor** під час `spin()` — не блокуйте їх довгими операціями.

## Імена й простори імен
- Відносне ім'я `chatter` у вузлі з простором `/robot1` стає `/robot1/chatter` — так запускають кілька однакових роботів.
- Приватне `~/status` → `/<вузол>/status`.
- Перейменування без зміни коду: `ros2 run pkg node --ros-args -r chatter:=/talk -r __ns:=/robot1`.

## Дистрибутиви
LTS-версії виходять раз на два роки й підтримуються 5 років: **Humble** (Ubuntu 22.04), **Jazzy** (Ubuntu 24.04). Між дистрибутивами вузли зазвичай сумісні по мережі лише для простих типів — краще тримати однакову версію на всіх машинах.

Дивіться також: [Робочий простір і colcon](article:32-ros2-workspace), [QoS](article:33-ros2-qos), [DDS і мережа](article:34-ros2-dds-network).

## Джерела
- [Документація ROS 2 Jazzy: Concepts](https://docs.ros.org/en/jazzy/Concepts.html)
- [Tutorials: Beginner CLI tools](https://docs.ros.org/en/jazzy/Tutorials/Beginner-CLI-Tools.html)
