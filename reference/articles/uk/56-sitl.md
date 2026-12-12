# SITL: польотник без заліза
<!-- category: Дрони; tags: sitl simulation симуляція симулятор sim_vehicle.py ardupilot px4 make px4_sitl gazebo gz jmavsim mavproxy 14550 5760 hil тестування місія без дрона wsl docker; summary: Як запустити справжню прошивку ArduPilot або PX4 на комп'ютері з фізичною моделлю, підключити до неї наземну станцію й ROS 2, і для чого це потрібно — тестувати місії, параметри, failsafe й власний код без ризику для заліза. -->

**SITL** (Software In The Loop) — прошивка автопілота, зібрана як звичайна програма для ПК. Замість датчиків — фізична модель апарата (вбудована в ArduPilot або Gazebo в PX4). Усе інше — параметри, режими, failsafe, MAVLink — як на справжньому дроні.

## Навіщо
- Перевірити місію, геозону, failsafe до виходу в поле.
- Налагодити власний код (MAVLink-скрипт, ROS 2-вузол, Lua-скрипт) без ризику.
- Вивчити режими й параметри.

## ArduPilot
Встановлення (Linux або WSL2 на Windows):
```bash
git clone --recurse-submodules https://github.com/ArduPilot/ardupilot.git
cd ardupilot
Tools/environment_install/install-prereqs-ubuntu.sh -y
. ~/.profile
./waf configure --board sitl && ./waf copter
```
Запуск:
```bash
Tools/autotest/sim_vehicle.py -v ArduCopter -f quad --console --map --out=udp:127.0.0.1:14550
```
- `-v` — апарат (ArduCopter, ArduPlane, Rover, ArduSub), `-f` — рама (quad, hexa, heli, plane, quadplane…).
- `--out` — додатковий вихід MAVLink для GCS. Без нього — TCP 5760 (головний порт SITL) і UDP 14550 через MAVProxy.
- `--custom-location=lat,lon,alt,heading` або `-L` — місце старту.
- `--speedup 5` — прискорення часу.
- `--enable-dds` — клієнт ROS 2 ([PX4 і ArduPilot з ROS 2](article:53-px4-ros2)).

## PX4
```bash
git clone --recursive https://github.com/PX4/PX4-Autopilot.git
cd PX4-Autopilot
bash ./Tools/setup/ubuntu.sh
make px4_sitl gz_x500          # Gazebo (Harmonic): квадрокоптер x500
```
- Інші моделі: `gz_x500_depth` (з камерою глибини), `gz_standard_vtol`, `gz_rc_cessna`, `gz_r1_rover`.
- Місце старту — змінні `PX4_HOME_LAT`, `PX4_HOME_LON`, `PX4_HOME_ALT`; прискорення — `PX4_SIM_SPEED_FACTOR`.
- MAVLink для GCS — UDP 14550 автоматично; агент DDS — UDP 8888.

## У цій програмі
Вкладка **🧪 SITL і ROS 2**:
1. Оберіть автопілот, каталог з кодом, апарат і раму, місце старту, прискорення.
2. Внизу видно готову команду; «📋 Команда» копіює її для терміналу.
3. «▶ Запустити SITL» — вивід процесу йде в журнал. Коли SITL готовий, програма сама підключається до UDP 14550 і відкриває вкладку «✈ Політ».
4. Для ROS 2 — кнопки «Відкрити агента: профіль PX4 / ArduPilot».

Без SITL можна обійтися **вбудованим симулятором** (тип з'єднання «🧪 Симулятор»): він імітує ArduCopter із параметрами й місією, але без фізики — для перевірки інтерфейсу й скриптів.

> [!NOTE] Windows
> ArduPilot і PX4 SITL найпростіше запускати у WSL2 (Ubuntu). UDP 14550 з WSL2 доступний у Windows через `localhost` у новіших збірках, інакше додайте `--out=udp:<IP Windows>:14550`.

## Джерела
- [ArduPilot: SITL Simulator](https://ardupilot.org/dev/docs/sitl-simulator-software-in-the-loop.html)
- [ArduPilot: Setting up SITL on Linux](https://ardupilot.org/dev/docs/setting-up-sitl-on-linux.html)
- [PX4: Simulation](https://docs.px4.io/main/en/simulation/)
- [PX4: Gazebo Simulation](https://docs.px4.io/main/en/sim_gazebo_gz/)
