# ROS 2: rosbag2 — recording and playback
<!-- category: ROS 2; tags: ros2 bag rosbag rosbag2 record play mcap sqlite3 info qos override storage compression filter csv use_sim_time clock; summary: Recording topics into a bag, the mcap and sqlite3 formats, playback with a clock, filtering, converting and analysing recordings. -->

**rosbag2** records topic messages to a file and plays them back as if the robot were running now. It is essential for debugging algorithms without the robot.

## Recording
```bash
ros2 bag record -o run1 /scan /odom /tf /tf_static     # selected topics
ros2 bag record -a -o all                              # everything (careful with cameras)
ros2 bag record -o run2 -e "/camera/.*" -x ".*compressed.*"   # include / exclude regex
ros2 bag record -o run3 --max-bag-duration 300 /scan   # split into 5-minute files
```
- The default format since Iron/Jazzy is **MCAP** (fast; opens in Foxglove). The older one is `-s sqlite3`.
- Always record `/tf_static` together with `/tf`, or the replayed TF tree will be incomplete.

## Info and playback
```bash
ros2 bag info run1
ros2 bag play run1 --clock                 # publish /clock → nodes with use_sim_time
ros2 bag play run1 -r 0.5 -l               # half speed, looping
ros2 bag play run1 --topics /scan          # only one topic
ros2 bag play run1 --start-offset 30       # from second 30
```
During playback, **stop the real drivers**, or the topic will have two sources.

## QoS during playback
Recorded QoS is replayed as is. The map (`/map`) is recorded with TRANSIENT_LOCAL; if something doesn't connect, use an override file:
```yaml
/map:
  durability: transient_local
  reliability: reliable
  history: keep_last
  depth: 1
```
`ros2 bag play run1 --qos-profile-overrides-path qos.yaml`

## Analysis without playback
- In this app: ROS 2 → **"Bag viewer"** shows topics with rates, a plot of any numeric field over time, and exports a topic to CSV.
- Python: `rosbag2_py.SequentialReader` + `rclpy.serialization.deserialize_message`.
- `ros2 bag convert` merges, splits or changes the format.

## Tips
- Check free space: a 640×480 rgb8 camera at 30 Hz writes about 27 MB/s.
- Record to an SSD; on a Raspberry Pi, use a USB SSD rather than the SD card.
- Record `/rosout` too, so you have the node logs.

See also: [QoS](article:33-ros2-qos), [TF2](article:35-ros2-tf2).

## Sources
- [Recording and playing back data](https://docs.ros.org/en/jazzy/Tutorials/Beginner-CLI-Tools/Recording-And-Playing-Back-Data/Recording-And-Playing-Back-Data.html)
- [rosbag2 on GitHub](https://github.com/ros2/rosbag2)
