# SITL: a flight controller without hardware
<!-- category: Drones; tags: sitl simulation simulator sim_vehicle.py ardupilot px4 make px4_sitl gazebo gz jmavsim mavproxy 14550 5760 hil testing mission without a drone wsl docker; summary: How to run real ArduPilot or PX4 firmware on a computer with a physics model, connect a ground station and ROS 2 to it, and why — to test missions, parameters, failsafes and your own code without risking hardware. -->

**SITL** (Software In The Loop) is autopilot firmware built as an ordinary PC program. Instead of sensors there is a physics model of the vehicle (built into ArduPilot, Gazebo for PX4). Everything else (parameters, modes, failsafes, MAVLink) behaves as on a real drone.

## Why
- Check a mission, a geofence and failsafes before going to the field.
- Debug your own code (a MAVLink script, a ROS 2 node, a Lua script) without risk.
- Learn the modes and parameters.

## ArduPilot
Installation (Linux, or WSL2 on Windows):
```bash
git clone --recurse-submodules https://github.com/ArduPilot/ardupilot.git
cd ardupilot
Tools/environment_install/install-prereqs-ubuntu.sh -y
. ~/.profile
./waf configure --board sitl && ./waf copter
```
Running:
```bash
Tools/autotest/sim_vehicle.py -v ArduCopter -f quad --console --map --out=udp:127.0.0.1:14550
```
- `-v` is the vehicle (ArduCopter, ArduPlane, Rover, ArduSub), `-f` the frame (quad, hexa, heli, plane, quadplane…).
- `--out` adds a MAVLink output for a GCS. Without it there is TCP 5760 (the main SITL port) and UDP 14550 through MAVProxy.
- `--custom-location=lat,lon,alt,heading` or `-L` sets the start location.
- `--speedup 5` speeds up time.
- `--enable-dds` enables the ROS 2 client ([PX4 and ArduPilot with ROS 2](article:53-px4-ros2)).

## PX4
```bash
git clone --recursive https://github.com/PX4/PX4-Autopilot.git
cd PX4-Autopilot
bash ./Tools/setup/ubuntu.sh
make px4_sitl gz_x500          # Gazebo (Harmonic): x500 quadcopter
```
- Other models: `gz_x500_depth` (with a depth camera), `gz_standard_vtol`, `gz_rc_cessna`, `gz_r1_rover`.
- Start location: the `PX4_HOME_LAT`, `PX4_HOME_LON`, `PX4_HOME_ALT` variables; speed-up: `PX4_SIM_SPEED_FACTOR`.
- MAVLink for a GCS is on UDP 14550 automatically; the DDS agent on UDP 8888.

## In this application
The **🧪 SITL and ROS 2** tab:
1. Choose the autopilot, source directory, vehicle and frame, start location and speed-up.
2. The ready command is shown below; "📋 Command" copies it for a terminal.
3. "▶ Start SITL": process output goes to the log. When SITL is ready, the app connects to UDP 14550 and opens the "✈ Flight" tab.
4. For ROS 2: the "Open agent: PX4 / ArduPilot profile" buttons.

Without SITL you can use the **built-in simulator** (the "🧪 Simulator" connection type): it imitates an ArduCopter with parameters and a mission, but without physics, which is enough to check the interface and scripts.

> [!NOTE] Windows
> ArduPilot and PX4 SITL are easiest to run in WSL2 (Ubuntu). Newer builds expose UDP 14550 from WSL2 on Windows `localhost`; otherwise add `--out=udp:<Windows IP>:14550`.

## Sources
- [ArduPilot: SITL Simulator](https://ardupilot.org/dev/docs/sitl-simulator-software-in-the-loop.html)
- [ArduPilot: Setting up SITL on Linux](https://ardupilot.org/dev/docs/setting-up-sitl-on-linux.html)
- [PX4: Simulation](https://docs.px4.io/main/en/simulation/)
- [PX4: Gazebo Simulation](https://docs.px4.io/main/en/sim_gazebo_gz/)
