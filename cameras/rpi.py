"""Камери Raspberry Pi через SSH: CSI-модулі (rpicam-apps / libcamera-apps) і USB-камери, підключені до плати.

Відео йде MJPEG-кадрами в stdout SSH-каналу — не треба відкривати порти, налаштовувати брандмауер чи
ставити на плату сервер. Знімок у повній роздільності — rpicam-still у stdout."""
from core.i18n import _T, _TF
import re
import shlex

PROBE = r"""
echo "##RPICAM"
if command -v rpicam-hello >/dev/null 2>&1; then rpicam-hello --list-cameras 2>&1;
elif command -v libcamera-hello >/dev/null 2>&1; then libcamera-hello --list-cameras 2>&1;
else echo "EDT_NO_RPICAM"; fi
echo "##V4L2"
if command -v v4l2-ctl >/dev/null 2>&1; then v4l2-ctl --list-devices 2>&1; else echo "EDT_NO_V4L2CTL"; fi
echo "##VIDEO"
ls /dev/video* 2>/dev/null
echo "##TOOLS"
for t in ffmpeg v4l2-ctl rpicam-vid libcamera-vid rpicam-still libcamera-still; do command -v $t >/dev/null 2>&1 && echo $t; done
echo "##MODEL"
tr -d '\0' < /proc/device-tree/model 2>/dev/null; echo
echo "##CONFIG"
grep -hE '^[[:space:]]*(camera_auto_detect|start_x|gpu_mem|dtoverlay=(imx|ov|arducam))' /boot/firmware/config.txt /boot/config.txt 2>/dev/null
echo "##PROCS"
pgrep -a -f 'rpicam|libcamera|motion|mjpg_streamer|mediamtx|ffmpeg|picamera2|camera-streamer' 2>/dev/null | grep -v pgrep
echo "##END"
"""


def _sections(text):
    out, cur = {}, None
    for line in text.splitlines():
        if line.startswith("##"):
            cur = line[2:].strip()
            out[cur] = []
        elif cur:
            out[cur].append(line)
    return out


def parse_probe(text):
    """→ dict(csi=[{index, sensor, w, h, modes:[(w,h,fps)]}], usb=[{name, device}], tools=set, model, config,
    procs, raw, has_rpicam, rpicam_error)."""
    sec = _sections(text)
    csi = []
    rp = sec.get("RPICAM", [])
    for line in rp:
        m = re.match(r"^\s*(\d+)\s*:\s*(\S+)\s*\[(\d+)x(\d+)", line)
        if m:
            csi.append({"index": int(m.group(1)), "sensor": m.group(2), "w": int(m.group(3)), "h": int(m.group(4)),
                        "modes": []})
            continue
        if csi:
            for w, h, fps in re.findall(r"(\d+)x(\d+) \[([\d.]+) fps", line):
                csi[-1]["modes"].append((int(w), int(h), float(fps)))
    usb = []
    name = None
    taken = set()
    for line in sec.get("V4L2", []):
        if line and not line.startswith(("\t", " ")):
            name = line.rstrip(":").strip()
            continue
        dev = line.strip()
        # перший /dev/videoN USB-пристрою — відео, наступні зазвичай метадані
        if name and "usb-" in name and dev.startswith("/dev/video") and name not in taken:
            taken.add(name)
            usb.append({"name": re.sub(r"\s*\(usb-[^)]*\)\s*$", "", name), "device": dev})
    tools = {t.strip() for t in sec.get("TOOLS", []) if t.strip()}
    rp_text = "\n".join(rp)
    return {"csi": csi, "usb": usb, "tools": tools, "model": " ".join(sec.get("MODEL", [])).strip(),
            "config": [c.strip() for c in sec.get("CONFIG", []) if c.strip()],
            "procs": [p for p in sec.get("PROCS", []) if p.strip()],
            "has_rpicam": "EDT_NO_RPICAM" not in rp_text,
            "no_cameras": "No cameras available" in rp_text, "raw": text}


def probe_hints(info):
    """Підказки, якщо камер не видно або щось заважає. → [(kind, текст)]"""
    tips = []
    if not info["has_rpicam"] and not info["usb"]:
        tips.append(("err", _T("На платі немає rpicam-apps: sudo apt install rpicam-apps (на старих Raspberry Pi OS — "
                               "libcamera-apps). Для USB-камер потрібен ffmpeg або v4l-utils.")))
    cfg = " ".join(info["config"])
    if re.search(r"start_x\s*=\s*1", cfg):
        tips.append(("err", _T("Увімкнено старий стек камери (start_x=1 / «Legacy Camera» у raspi-config) — rpicam "
                               "його не бачить. Вимкніть Legacy Camera і перезавантажте плату.")))
    if info["has_rpicam"] and not info["csi"]:
        t = _T("CSI-камеру не знайдено. Перевірте: шлейф вставлено контактами до роз'єму (на Pi 4 — до HDMI, на Pi 5 "
               "використовуйте 22-пін кабель і порт CAM), фіксатор закрито; живлення вимкнено під час підключення.")
        if re.search(r"camera_auto_detect\s*=\s*0", cfg):
            t += _T(" У config.txt camera_auto_detect=0 — поверніть 1 або додайте dtoverlay=<сенсор> (imx219, imx477, "
                    "ov5647…).")
        else:
            t += _T(" Для сторонніх модулів (Arducam тощо) у /boot/firmware/config.txt потрібні camera_auto_detect=0 і "
                    "dtoverlay=<сенсор>. Після змін — sudo reboot.")
        tips.append(("warn", t))
    if info["procs"]:
        tips.append(("warn", _TF('Камерою вже може користуватися інший процес на платі: {0}. Одночасно камеру '
                                 'відкриває лише одна програма.', "; ".join(info["procs"][:3]))))
    if info["usb"] and not ({"ffmpeg", "v4l2-ctl"} & info["tools"]):
        tips.append(("warn", _T("Для USB-камери на платі потрібен ffmpeg (sudo apt install ffmpeg) або v4l-utils.")))
    return tips


def csi_stream_command(index=0, w=1280, h=720, fps=30, quality=80, hflip=False, vflip=False, rotate180=False):
    opts = ["-t", "0", "-n", "--codec", "mjpeg", "--camera", str(int(index)), "--width", str(int(w)),
            "--height", str(int(h)), "--framerate", str(int(fps)), "-q", str(int(quality)), "--flush"]
    if hflip:
        opts.append("--hflip")
    if vflip:
        opts.append("--vflip")
    if rotate180:
        opts += ["--rotation", "180"]
    args = " ".join(shlex.quote(o) for o in opts)
    return ('C=$(command -v rpicam-vid || command -v libcamera-vid) || { echo EDT_NO_RPICAM >&2; exit 127; }; '
            f'exec "$C" {args} -o -')


def usb_stream_command(device="/dev/video0", w=1280, h=720, fps=30, fmt="mjpeg", tools=None):
    """USB-камера на платі: ffmpeg (MJPEG без перекодування або YUYV → MJPEG) або v4l2-ctl (лише MJPEG)."""
    dev = shlex.quote(device)
    size = f"{int(w)}x{int(h)}"
    if fmt == "mjpeg":
        ff = (f"ffmpeg -hide_banner -loglevel error -f v4l2 -input_format mjpeg -video_size {size} "
              f"-framerate {int(fps)} -i {dev} -c:v copy -f mjpeg -")
    else:
        ff = (f"ffmpeg -hide_banner -loglevel error -f v4l2 -input_format yuyv422 -video_size {size} "
              f"-framerate {int(fps)} -i {dev} -c:v mjpeg -q:v 5 -f mjpeg -")
    v4l = (f"v4l2-ctl -d {dev} --set-fmt-video=width={int(w)},height={int(h)},pixelformat=MJPG "
           f"--set-parm={int(fps)} --stream-mmap --stream-count=0 --stream-to=-")
    if fmt != "mjpeg":
        return f'command -v ffmpeg >/dev/null 2>&1 || {{ echo EDT_NO_FFMPEG >&2; exit 127; }}; exec {ff}'
    return (f'if command -v ffmpeg >/dev/null 2>&1; then exec {ff}; '
            f'elif command -v v4l2-ctl >/dev/null 2>&1; then exec {v4l}; '
            f'else echo EDT_NO_FFMPEG >&2; exit 127; fi')


def still_command(index=0, w=0, h=0):
    opts = ["-n", "-t", "1500", "--camera", str(int(index)), "-e", "jpg"]
    if w and h:
        opts += ["--width", str(int(w)), "--height", str(int(h))]
    args = " ".join(shlex.quote(o) for o in opts)
    return ('C=$(command -v rpicam-still || command -v libcamera-still) || { echo EDT_NO_RPICAM >&2; exit 127; }; '
            f'exec "$C" {args} -o -')


def stream_hint(stderr, code):
    """Пояснення, чому команда камери на платі завершилась."""
    t = stderr or ""
    low = t.lower()
    last = "\n".join(l for l in t.strip().splitlines()[-6:])
    if "EDT_NO_RPICAM" in t:
        return _T("На платі немає rpicam-vid / libcamera-vid: sudo apt install rpicam-apps")
    if "EDT_NO_FFMPEG" in t:
        return _T("Для USB-камери на платі потрібен ffmpeg (sudo apt install ffmpeg) або v4l-utils.")
    if "pipeline handler in use" in low or "device or resource busy" in low or "failed to acquire camera" in low:
        return _TF('Камера зайнята іншим процесом на платі (motion, mediamtx, інший rpicam…). Зупиніть його.\n\n{0}', last)
    if "no cameras available" in low:
        return _T("rpicam не бачить жодної камери — перевірте шлейф і config.txt (кнопка «Знайти камери» покаже "
                  "підказки).")
    if "cannot allocate memory" in low or "failed to allocate" in low or "dmaheap" in low:
        return _TF('Не вистачає пам\'яті для буферів камери — зменште роздільність або збільште CMA '
                   '(dtoverlay=vc4-kms-v3d,cma-512).\n\n{0}', last)
    if "unrecognised option" in low or "unrecognized option" in low:
        return _TF('Стара версія rpicam/libcamera не підтримує параметр — оновіть: sudo apt update && sudo apt '
                   'full-upgrade.\n\n{0}', last)
    if "inappropriate ioctl" in low or "invalid argument" in low:
        return _TF('Камера не підтримує вибрані роздільність / FPS / формат. Спробуйте інший режим.\n\n{0}', last)
    if code == 127:
        return _TF('Команду не знайдено на платі.\n\n{0}', last)
    return last or _TF('Команда камери завершилась (код {0})', code)
