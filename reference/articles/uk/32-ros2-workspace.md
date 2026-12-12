# ROS 2: робочий простір, пакети й colcon
<!-- category: ROS 2; tags: ros2 colcon workspace робочий простір package пакет ament cmake python setup.bash overlay underlay rosdep package.xml build install symlink; summary: Як влаштований робочий простір ROS 2, створення пакета на Python і C++, збирання colcon, overlay і залежності через rosdep. -->

## Структура
```
~/ros2_ws/
  src/          ← ваші пакети (git-репозиторії)
  build/        ← проміжні файли збирання
  install/      ← результат; звідси запускається
  log/          ← журнали colcon
```
**Underlay** — базовий ROS (`/opt/ros/jazzy`), **overlay** — ваш робочий простір поверх нього. Пакет з overlay перекриває однойменний з underlay.

## Новий пакет
```bash
cd ~/ros2_ws/src
ros2 pkg create --build-type ament_python my_robot --dependencies rclpy std_msgs
ros2 pkg create --build-type ament_cmake my_driver --dependencies rclcpp sensor_msgs
```
- `package.xml` — назва, версія, залежності (`<depend>`, `<exec_depend>`).
- Python: точки входу в `setup.py` → `entry_points={"console_scripts": ["talker = my_robot.talker:main"]}`.
- C++: `add_executable`, `ament_target_dependencies`, `install(TARGETS …)` у `CMakeLists.txt`.
- Launch- і конфіг-файли треба **встановити** (`data_files` у setup.py або `install(DIRECTORY launch config …)`), інакше `ros2 launch` їх не знайде.

## Збирання
```bash
cd ~/ros2_ws
rosdep install --from-paths src --ignore-src -y     # системні залежності з package.xml
colcon build --symlink-install                       # Python і конфіги — посиланнями, без перезбирання
colcon build --packages-select my_robot              # лише один пакет
colcon build --packages-up-to my_robot               # пакет і все, від чого він залежить
source install/setup.bash
ros2 run my_robot talker
```
- `--symlink-install` — зміни в Python-файлах діють одразу; нові файли й зміни `setup.py` все одно потребують `colcon build`.
- `colcon test && colcon test-result --verbose` — тести пакетів.
- Збирати й source-ити в **різних** терміналах: збирання в терміналі, де вже source-нуто цей самий overlay, дає дивні помилки.

## Типові проблеми
| Симптом | Причина |
|---|---|
| `Package 'x' not found` | не виконано `source install/setup.bash` або пакет не зібрався |
| `No executable found` | немає точки входу в setup.py / `install(TARGETS)` |
| Зміни в коді C++ не діють | не перезібрано; у Python — нема `--symlink-install` |
| Старий код після перейменування | видалити `build/ install/` цього пакета |
| Конфлікт версій | у шляху два робочі простори з однаковим пакетом — перевірте `echo $AMENT_PREFIX_PATH` |

У розділі ROS 2 цієї програми поле «робочий простір» робить те саме, що `source ~/ros2_ws/install/setup.bash`, а вкладка «Lifecycle і launch» знаходить launch-файли в `src/`.

Дивіться також: [Вузли й теми](article:31-ros2-basics), [Launch-файли](article:36-ros2-launch).

## Джерела
- [Creating a workspace](https://docs.ros.org/en/jazzy/Tutorials/Beginner-Client-Libraries/Creating-A-Workspace/Creating-A-Workspace.html)
- [Using colcon to build packages](https://docs.ros.org/en/jazzy/Tutorials/Beginner-Client-Libraries/Colcon-Tutorial.html)
