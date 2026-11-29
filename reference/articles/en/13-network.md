# Networking: ports, subnets, addresses
<!-- category: Networking; tags: network port tcp udp subnet cidr mask private ip mqtt rtsp mdns ssh; summary: Private ranges, subnet masks, ports you meet in hardware and network diagnostics. -->

## Private ranges
| Range | Purpose |
|---|---|
| 10.0.0.0/8 | private networks |
| 172.16.0.0/12 | private networks (172.16…172.31) |
| 192.168.0.0/16 | home routers |
| 169.254.0.0/16 | link-local: DHCP didn't answer |
| 100.64.0.0/10 | ISP CGNAT, Tailscale |
| 127.0.0.0/8 | this computer |

## Masks
| CIDR | Mask | Usable hosts |
|---|---|---|
| /8 | 255.0.0.0 | 16,777,214 |
| /16 | 255.255.0.0 | 65,534 |
| /22 | 255.255.252.0 | 1022 |
| /24 | 255.255.255.0 | 254 |
| /25 | 255.255.255.128 | 126 |
| /28 | 255.255.255.240 | 14 |
| /30 | 255.255.255.252 | 2 |

## Ports you meet with hardware
| Port | Protocol |
|---|---|
| 22/tcp | SSH, SFTP |
| 23/tcp | Telnet (unencrypted) |
| 53 | DNS |
| 67, 68/udp | DHCP |
| 80, 443/tcp | HTTP, HTTPS |
| 81/tcp | ESP32-CAM MJPEG stream |
| 123/udp | NTP |
| 502/tcp | Modbus TCP |
| 554/tcp | RTSP (IP cameras) |
| 1883 / 8883/tcp | MQTT / MQTT over TLS |
| 1900/udp | SSDP / UPnP |
| 3232/udp | ArduinoOTA (ESP32); 8266 — ESP8266 |
| 3702/udp | ONVIF WS-Discovery |
| 5353/udp | mDNS (*.local) |
| 5555/tcp | ADB over network |
| 8080/tcp | alternative HTTP |

## Diagnostics
```
ping -c 4 192.168.1.1
traceroute 8.8.8.8
ip route ; ip neigh                # routes and neighbours (ARP)
avahi-browse -art                  # mDNS services
nc -zv 192.168.1.50 22             # is the port open
```
The "IoT & network" section does the same with charts.
