# ROS 2: керовані вузли (lifecycle) і Nav2
<!-- category: ROS 2; tags: ros2 lifecycle managed node керований вузол configure activate deactivate nav2 navigation amcl map_server slam_toolbox planner controller bt_navigator costmap goal_pose initialpose; summary: Стани керованих вузлів ROS 2 і переходи між ними, як Nav2 використовує lifecycle, складові Nav2 і як дати роботу ціль. -->

## Керовані вузли
Звичайний вузол починає працювати одразу. **Керований** (lifecycle) проходить стани, і зовнішній менеджер вирішує, коли його вмикати:
```
unconfigured ──configure──► inactive ──activate──► active
      ▲                         │  ◄──deactivate──    │
      └────────cleanup──────────┘                     │
              будь-який ──shutdown──► finalized
```
- **configure** — прочитати параметри, відкрити порт, виділити пам'ять;
- **activate** — почати публікувати й обробляти;
- **deactivate** — призупинити без втрати налаштувань.

Навіщо: запускати систему в передбачуваному порядку (спершу карта, потім локалізація, потім планувальник) і безпечно перезапускати частини.
```bash
ros2 lifecycle nodes
ros2 lifecycle get /map_server
ros2 lifecycle set /map_server configure
ros2 lifecycle set /map_server activate
```
У цій програмі: ROS 2 → **«Lifecycle і launch»** показує всі керовані вузли зі станами й кнопками доступних переходів.

## Nav2 — з чого складається
| Вузол | Роль |
|---|---|
| `map_server` | віддає збережену карту `/map` |
| `amcl` | локалізація на карті за лідаром → map→odom |
| `slam_toolbox` | будує карту й локалізує одночасно (замість map_server + amcl) |
| `planner_server` | глобальний маршрут `/plan` |
| `controller_server` | локальний рух уздовж маршруту → `/cmd_vel` |
| `behavior_server` | відновлення: обертання, відступ, очікування |
| `bt_navigator` | дерево поведінки, що керує всім; action `navigate_to_pose` |
| `lifecycle_manager` | переводить усі вузли в active у правильному порядку |

Вимоги: TF `map→odom→base_link`, `/scan` (або інший датчик), `/odom`, і база, що слухає `/cmd_vel`.

## Як дати ціль
- RViz: «2D Pose Estimate» (`/initialpose`) — де робот зараз, потім «Nav2 Goal» (`/goal_pose`).
- Ця програма: ROS 2 → **«Карта»** → «📍 Початкова поза» і «🎯 Ціль Nav2» — клацнути й потягнути в напрямку.
- Action з відгуком: `ros2 action send_goal /navigate_to_pose nav2_msgs/action/NavigateToPose "{pose: {header: {frame_id: map}, pose: {position: {x: 1.0}}}}" --feedback`.

## Коли не їде
| Симптом | Перевірити |
|---|---|
| Вузли Nav2 у стані inactive | lifecycle_manager чекає на TF або карту — дивіться його лог |
| «Робот поза картою» | не задано початкову позу для AMCL |
| План є, руху немає | хто слухає `/cmd_vel`, чи не заблокований робот у costmap (радіус робота, inflation) |
| Крутиться на місці | невірна орієнтація лідара в TF або одометрія з неправильним знаком |

Дивіться також: [TF2](article:35-ros2-tf2), [ros2_control](article:39-ros2-control).

## Джерела
- [Managed nodes (design)](https://design.ros2.org/articles/node_lifecycle.html)
- [Nav2 documentation](https://docs.nav2.org/)
