# Linux для вбудованих систем: шпаргалка
<!-- category: Програмне; tags: linux dmesg lsusb udev systemctl journalctl dd scp rsync permissions dialout; summary: Залізо, сервіси, файли, SD-карти, мережа й процеси — команди для роботи з платою. -->

## Залізо
```
dmesg -w                          # повідомлення ядра наживо (підключили пристрій — дивіться тут)
lsusb ; lsusb -t                  # USB-пристрої і дерево
ls -l /dev/serial/by-id/          # стабільні імена Serial-адаптерів
udevadm info -a -n /dev/ttyUSB0   # атрибути для udev-правила
sudo usermod -aG dialout,plugdev $USER   # доступ до портів (перелогінитись)
```

## Сервіси
```
systemctl status myapp
sudo systemctl enable --now myapp
journalctl -u myapp -f            # лог сервісу наживо
journalctl -b -p err              # помилки з поточного завантаження
```

## Файли й копіювання
```
scp fw.bin pi@raspberrypi.local:/tmp/
rsync -avz --progress build/ pi@host:~/app/
ssh-copy-id pi@host               # вхід за ключем
```

## SD-картки й образи
```
lsblk                             # знайти карту (sdX / mmcblkX) — ПЕРЕВІРТЕ ДВІЧІ
sudo dd if=image.img of=/dev/sdX bs=4M status=progress conv=fsync
sudo dd if=/dev/sdX of=backup.img bs=4M status=progress
xz -dc image.img.xz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
```

## Мережа
```
ip -br a                          # адреси
nmcli dev wifi list               # Wi-Fi поруч
nmcli dev wifi connect "SSID" password "pass"
ss -tulpn                         # хто слухає порти
```

## Процеси й ресурси
```
htop ; free -h ; df -h
lsof /dev/ttyUSB0                 # хто тримає порт
sudo fuser -k /dev/ttyUSB0        # звільнити
```
