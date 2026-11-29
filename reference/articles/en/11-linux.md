# Linux for embedded: cheat sheet
<!-- category: Software; tags: linux dmesg lsusb udev systemctl journalctl dd scp rsync permissions dialout; summary: Hardware, services, files, SD cards, networking and processes — commands for working on a board. -->

## Hardware
```
dmesg -w                          # kernel messages live (plug a device in and watch)
lsusb ; lsusb -t                  # USB devices and tree
ls -l /dev/serial/by-id/          # stable names for serial adapters
udevadm info -a -n /dev/ttyUSB0   # attributes for a udev rule
sudo usermod -aG dialout,plugdev $USER   # port access (log in again)
```

## Services
```
systemctl status myapp
sudo systemctl enable --now myapp
journalctl -u myapp -f            # service log live
journalctl -b -p err              # errors since this boot
```

## Files and copying
```
scp fw.bin pi@raspberrypi.local:/tmp/
rsync -avz --progress build/ pi@host:~/app/
ssh-copy-id pi@host               # key login
```

## SD cards and images
```
lsblk                             # find the card (sdX / mmcblkX) — CHECK TWICE
sudo dd if=image.img of=/dev/sdX bs=4M status=progress conv=fsync
sudo dd if=/dev/sdX of=backup.img bs=4M status=progress
xz -dc image.img.xz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
```

## Network
```
ip -br a                          # addresses
nmcli dev wifi list               # nearby Wi-Fi
nmcli dev wifi connect "SSID" password "pass"
ss -tulpn                         # who listens on which port
```

## Processes and resources
```
htop ; free -h ; df -h
lsof /dev/ttyUSB0                 # who holds the port
sudo fuser -k /dev/ttyUSB0        # free it
```
