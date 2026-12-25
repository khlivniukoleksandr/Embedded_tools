"""Безпека змін мережі на віддаленій платі: класифікація ризику та «захищене» застосування з відкатом.

ПРОТОКОЛ (UI):
 1. Перед класифікацією ПОВТОРІТЬ probe (detect.PROBE_CMD): active_conns, маршрути, інтерфейс сесії застарівають
    одразу після змін. risk(op, caps).session=True → застосовувати лише через build_guarded.
 2. g = build_guarded(кроки, …); run(g.command, sudo, g.stdin) — вимагає root (runner не додає sudo, якщо
    caps.is_root). НЕ логуйте g.command/g.script/g.stdin (у них можуть бути секрети) — лише Result.message.
    Вивід розбирає parse_guarded (op_id, mode, провалені кроки, abort-причина).
 3. Якщо runner повернув таймаут/обрив з'єднання під час guarded-команди — результат НЕВІДОМИЙ: перепідключіться
    НОВИМ SSH-з'єднанням і опитайте build_status(op_id) (потрібен sudo) → parse_status.
 4. Зачекайте 3–5 с після завершення кроків (DHCP/Wi-Fi стабілізуються), відкрийте НОВЕ SSH-з'єднання і лише
    якщо воно працює — build_confirm(op_id) (sudo). Не підтверджено за timeout с → відкат. Результат підтвердження —
    за надрукованим токеном (EDT_CONFIRMED / EDT_REVERTED / EDT_BUSY / EDT_UNKNOWN), а не за кодом виходу.
    build_revert_now(op_id) — відкотити негайно (кнопка «Скасувати»): рішення фіксується атомарно, відкат іде
    відокремлено від SSH-каналу (EDT_REVERTING), підсумок — через build_status.
 5. Відлік рахує сторож НА ПЛАТІ: build_status для pending друкує `left=<с>` (parse_left) — синхронізуйте за ним
    таймер UI. Фінальні стани — лише confirmed / reverted / aborted; pending / reverting / busy, обрив чи відсутність
    токена (status_token/decision_token повертають "") — опитуйте далі. Поки операція не вирішена, нова зміна
    отримає EDT_ABORT pending (захист від накладання бекапів).

МЕХАНІЗМИ ВІДКАТУ (режим mode у виводі: cp | file):
 * cp (основний, NetworkManager ≥ 1.12 + busctl/gdbus): CheckpointCreate (rollback-таймер веде демон NM — переживає
   обрив SSH, logind/KillUserProcesses, працює з netplan, відновлює runtime IP/метрики). Після кроків —
   CheckpointAdjustRollbackTimeout(timeout+30: таймер NM — лише страховка, відкат веде watchdog через T, спершу
   відновлюючи Wi-Fi radio); підтвердження — CheckpointDestroy; негайно —
   CheckpointRollback. Стан Wi-Fi radio checkpoint НЕ відновлює — це робить файловий watchdog.
 * file (запасний, якщо D-Bus-виклик не вдався/NM < 1.12; та для wpa_cli): копія
   /etc/NetworkManager/system-connections і /etc/netplan (відновлення 90-NM-*.yaml + `netplan generate`, НІКОЛИ
   `netplan apply`), або wpa_supplicant.conf + `wpa_cli reconfigure; reconnect`. Відкат перезавантажує профілі
   (`nmcli con reload`) і піднімає колишні активні підключення (ethernet/wifi/gsm).
 Watchdog (файловий) запускається ПЕРЕД змінами через systemd-run (виходить із cgroup SSH-сесії), інакше setsid, інакше
 nohup-підоболонку; main чекає його квитанції wd_up ≤ 3 с (інакше EDT_ABORT nowatchdog без змін). Відлік T
 починається після steps_done (nmcli може виконуватись до 90 с). Рішення (підтвердити/відкотити) атомарне: mkdir
 `<dir>/decided`. Захист не діє, якщо бекап порожній → EDT_ABORT nobackup, зміни не застосовуються.

ОБМЕЖЕННЯ: wpa — best effort (IP/DHCP поза wpa_supplicant не відкочується); радіо Bluetooth/VPN/мости не
відновлюються; відкат може на мить розірвати активні підключення; бекап містить паролі Wi-Fi — каталог 0700 root,
копії видаляються після рішення (лишаються state-файли та log у /run|/tmp/edt-net-<id>, старі > 1 доби чистяться)."""
from __future__ import annotations

import re
import secrets as _secrets
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field

from core.i18n import _T

from .models import (
    Capabilities,
    Cmd,
    NetctlError,
    check_ifname,
    sh_c,
    stdin_head,
    stdin_payload,
    strip_ansi,
)
from .wpa import WPA_CONF_FIND

TIMEOUT_MIN, TIMEOUT_MAX, TIMEOUT_DEFAULT = 15, 600, 60
_ID_RE = re.compile(r"^[0-9a-f]{16}$")

#: Види операцій для risk/affects_session
OP_KINDS = frozenset({"wifi_radio_off", "wifi_radio_on", "wifi_connect", "disconnect", "ip_change", "priority", "forget",
                      "autoconnect", "hotspot_start", "bluetooth"})


@dataclass(frozen=True)
class Op:
    """Опис операції для класифікації. device — інтерфейс, uuid — підключення, uuids — для priority;
    enable — для autoconnect (False = вимкнення автопідключення)."""
    kind: str
    device: str = ""
    uuid: str = ""
    uuids: tuple[str, ...] = ()
    enable: bool = True


@dataclass(frozen=True)
class Risk:
    """session — може розірвати SSH-сесію зараз; reboot — після перезавантаження плата може не підключитись
    (вимкнено autoconnect / забутий профіль) — UI має показати попередження."""
    session: bool
    reboot: bool


_RISKY = {"wifi_radio_off", "wifi_radio_on", "wifi_connect", "disconnect", "ip_change", "priority", "forget", "hotspot_start"}


def risk(op: Op, caps: Capabilities) -> Risk:
    """Класифікація ризику (консервативна: при невизначеності — небезпечно).
    Локально (немає SSH_CONNECTION) → session=False. Невідомий/віртуальний інтерфейс сесії (lo, tun*, wg0, br0,
    docker…) → ризиковані операції небезпечні. wpa-бекенд при Wi-Fi-сесії: будь-яка Wi-Fi-операція небезпечна
    (active_conns порожні). Сесія через шлюз (session_routed): ризикує будь-який пристрій із default-маршрутом."""
    if op.kind not in OP_KINDS:
        raise NetctlError(_T("Невідомий тип операції"))
    reboot = caps.via_ssh and (op.kind == "forget" or (op.kind == "autoconnect" and not op.enable))
    return Risk(_session_risk(op, caps), reboot)


def affects_session(op: Op, caps: Capabilities) -> bool:
    return risk(op, caps).session


def _session_risk(op: Op, caps: Capabilities) -> bool:
    if not caps.via_ssh:
        return False
    sess = caps.session_iface
    if op.kind == "bluetooth":
        return sess.startswith("bnep")
    if op.kind == "autoconnect":
        # увімкнене автопідключення може одразу підняти профіль і змінити маршрут за замовчуванням
        return op.enable and caps.session_routed
    if not sess or caps.session_virtual:
        return True
    if caps.backend != "nm" and caps.session_is_wifi:
        return True
    routed = caps.session_routed
    default_devs = {r.dev for r in caps.default_routes}
    wifi_default = any(d in default_devs for d in caps.wifi_devices)
    active = set(caps.active_conns.values())
    if op.kind == "wifi_radio_on":
        # Wi-Fi після ввімкнення сам підключається й може перехопити маршрут сесії, що йде через шлюз
        return routed
    if op.kind == "wifi_radio_off":
        return caps.session_is_wifi or (routed and wifi_default)
    if op.kind in ("wifi_connect", "hotspot_start"):
        dev = op.device
        return (caps.session_is_wifi and dev in ("", sess)) or (routed and (dev in default_devs or (not dev and wifi_default)))
    if op.kind == "disconnect":
        return op.device == sess or (not op.device and caps.session_is_wifi) or (routed and op.device in default_devs)
    if op.kind in ("ip_change", "forget"):
        return not op.uuid or op.uuid in active
    if op.kind == "priority":
        return routed or caps.active_conns.get(sess, "") in op.uuids
    return False


# ---------------------------------------------------------------- shell-блоки

_CP_LIB = r"""NMD=org.freedesktop.NetworkManager
NMP=/org/freedesktop/NetworkManager
cpcall() {
  case $(cat "$D/dbus" 2>/dev/null) in
    busctl)
      case $1 in
        CheckpointAdjustRollbackTimeout) busctl call --system $NMD $NMP $NMD "$1" ou "$2" "$3" ;;
        *) busctl call --system $NMD $NMP $NMD "$1" o "$2" ;;
      esac ;;
    gdbus)
      case $1 in
        CheckpointAdjustRollbackTimeout) gdbus call --system --dest $NMD --object-path $NMP --method "$NMD.$1" "'$2'" "$3" ;;
        *) gdbus call --system --dest $NMD --object-path $NMP --method "$NMD.$1" "'$2'" ;;
      esac ;;
    *) return 1 ;;
  esac
}
"""

_NM_BACKUP = r"""SC=/etc/NetworkManager/system-connections
if [ -d "$SC" ] && cp -a "$SC" "$D/conns"; then echo 1 > "$D/has_conns"; fi
if [ -d /etc/netplan ] && cp -a /etc/netplan "$D/netplan"; then echo 1 > "$D/has_netplan"; fi
nmcli -t radio wifi > "$D/radio.wifi" 2>/dev/null
nmcli -t -e yes -f UUID,TYPE,DEVICE con show --active > "$D/active" 2>/dev/null
if command -v busctl >/dev/null 2>&1; then echo busctl > "$D/dbus"
elif command -v gdbus >/dev/null 2>&1; then echo gdbus > "$D/dbus"; fi
"""

_NM_RESTORE = r"""RADIO_CHG=0
restore_radio() {
  [ -s "$D/radio.wifi" ] || return 0
  if [ "$(cat "$D/radio.wifi")" = enabled ]; then
    if [ "$(nmcli -t radio wifi)" != enabled ]; then
      rfkill unblock wifi 2>/dev/null; nmcli radio wifi on; RADIO_CHG=1; sleep 3
    fi
  else
    nmcli radio wifi off
  fi
}
reup() {
  [ -f "$D/active" ] || return 0
  while IFS=: read -r u t dv; do
    case $t in
      802-11-wireless|wifi) ;;
      802-3-ethernet|ethernet|gsm) [ "$1" = wifi ] && continue ;;
      *) continue ;;
    esac
    [ -n "$u" ] || continue
    if [ ! -s "$D/changed" ] && nmcli -t -f UUID,DEVICE con show --active 2>/dev/null </dev/null | grep -q "^$u:$dv\$"; then continue; fi
    n=0
    while [ "$n" -lt 3 ]; do
      nmcli -w 30 con up uuid "$u" >/dev/null 2>&1 </dev/null && break
      n=$((n+1)); sleep 5
    done
  done < "$D/active"
}
if [ "$MODE" = cp ]; then
  restore_radio
  cpcall CheckpointRollback "$(cat "$D/cp" 2>/dev/null)" >/dev/null 2>&1
  if [ "$RADIO_CHG" = 1 ]; then reup wifi; fi
else
  : > "$D/changed"
  SC=/etc/NetworkManager/system-connections
  if [ -e "$D/has_conns" ]; then
    for f in "$SC"/*; do
      [ -e "$f" ] || continue
      if [ ! -e "$D/conns/${f##*/}" ]; then rm -f "$f"; echo "${f##*/}" >> "$D/changed"; fi
    done
    for f in "$D/conns"/*; do
      [ -e "$f" ] || continue
      b=${f##*/}
      cmp -s "$f" "$SC/$b" 2>/dev/null || { cp -a "$f" "$SC/$b"; echo "$b" >> "$D/changed"; }
    done
  fi
  if [ -e "$D/has_netplan" ]; then
    for f in /etc/netplan/90-NM-*.yaml; do
      [ -e "$f" ] || continue
      if [ ! -e "$D/netplan/${f##*/}" ]; then rm -f "$f"; echo "${f##*/}" >> "$D/changed"; fi
    done
    for f in "$D/netplan"/*; do
      [ -e "$f" ] || continue
      b=${f##*/}
      cmp -s "$f" "/etc/netplan/$b" 2>/dev/null || { cp -a "$f" "/etc/netplan/$b"; echo "$b" >> "$D/changed"; }
    done
    if [ -s "$D/changed" ] && command -v netplan >/dev/null 2>&1; then netplan generate; fi
  fi
  nmcli con reload
  restore_radio
  reup all
fi
"""


#: Перед бекапом: інша операція (вкладка/екземпляр програми) ще не вирішена. Інакше файловий бекап зберіг би вже
#: зламану конфігурацію і відкат повернув би саме її. Живим вважаємо лише процес, чий cmdline належить тій операції
#: (шлях сторожа `edt-net-<id>` або `ID=<id>` основного скрипта), — PID міг дістатися іншій програмі. Каталоги, старші
#: за T+420 с (T + очікування steps_done 300 с + запас), ігноруються. `by` = revert без `reverted`, confirming або
#: порожній (рішення ще виконується) — теж «не вирішено». pid і T власної операції записані до цього сканування.
_OVERLAP_GUARD = r"""now=$(date +%s)
for o in /run/edt-net-* /tmp/edt-net-*; do
  [ -d "$o" ] || continue
  [ "$o" = "$D" ] && continue
  oid=${o##*/edt-net-}
  m=$(stat -c %Y "$o/pid" 2>/dev/null); case $m in ''|*[!0-9]*) continue ;; esac
  t=$(cat "$o/T" 2>/dev/null); case $t in ''|*[!0-9]*) t=600 ;; esac
  [ $((now - m)) -gt $((t + 420)) ] && continue
  if [ -d "$o/decided" ]; then
    case $(cat "$o/decided/by" 2>/dev/null) in
      revert) [ -e "$o/reverted" ] || abort pending ;;
      ''|confirming) abort pending ;;
    esac
    continue
  fi
  for pf in "$o/wd_pid" "$o/pid"; do
    p=$(cat "$pf" 2>/dev/null)
    case $p in ''|*[!0-9]*) continue ;; esac
    [ -r "/proc/$p/cmdline" ] || continue
    if tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q -e "edt-net-$oid" -e "ID=$oid"; then
      abort pending
    fi
  done
done
"""

#: Стан уже ухваленого рішення (друкується, якщо mkdir decided не вдався)
_DECIDED_STATE = ('  if [ -e "$D/reverted" ]; then echo EDT_REVERTED\n'
                  '  elif [ "$(cat "$D/decided/by" 2>/dev/null)" = confirm ]; then echo EDT_CONFIRMED\n'
                  '  else echo EDT_BUSY; fi\n')


def _detached_revert() -> str:
    """Запуск revert.sh поза SSH-каналом (обрив сесії не зупинить відкат посередині); вивід — у $D/log."""
    cmd = 'sh "$D/revert.sh" have'
    return ('started=0\n'
            'if [ -d /run/systemd/system ] && command -v systemd-run >/dev/null 2>&1; then\n'
            f'  systemd-run --quiet --collect --unit "edt-net-$ID-rv" {cmd} >/dev/null 2>&1 && started=1\nfi\n'
            'if [ "$started" = 0 ]; then\n'
            '  if command -v setsid >/dev/null 2>&1; then\n'
            f'    setsid {cmd} >> "$D/log" 2>&1 < /dev/null &\n'
            '  else\n'
            f"    ( trap '' HUP PIPE; exec {cmd} ) < /dev/null >> \"$D/log\" 2>&1 &\n"
            '  fi\nfi\n')


def _wpa_restore(ifname: str) -> str:
    w = f"wpa_cli -i {ifname}"
    return ('if [ -f "$D/wpa.path" ] && [ -s "$D/wpa.conf" ]; then cp -a "$D/wpa.conf" "$(cat "$D/wpa.path")"; fi\n'
            f"{w} reconfigure\n{w} reconnect\n")


def _revert_body(backend: str, ifname: str | None) -> str:
    restore = _NM_RESTORE if backend == "nm" else _wpa_restore(ifname or "")
    return ("export LC_ALL=C\ntrap '' HUP PIPE\n" + (_CP_LIB if backend == "nm" else "")
            + 'if [ "$1" != have ]; then mkdir "$D/decided" 2>/dev/null || { echo EDT_BUSY; exit 0; }; fi\n'
            'echo revert > "$D/decided/by"\n'
            # кроки бачать decided і пропускаються; поточний крок доробляє — відновлюємо лише після нього
            'n=0\nwhile [ ! -e "$D/steps_done" ] && kill -0 "$(cat "$D/pid" 2>/dev/null)" 2>/dev/null && [ "$n" -lt 300 ]; do\n'
            '  sleep 1; n=$((n+1))\ndone\n'
            'MODE=$(cat "$D/mode" 2>/dev/null)\n'
            + restore
            + 'touch "$D/reverted"\nrm -rf "$D/conns" "$D/netplan" "$D/wpa.conf" "$D/active"\necho EDT_REVERTED\n')


def _watchdog_body(timeout: int) -> str:
    return ('export LC_ALL=C\necho $$ > "$D/wd_pid"\ntouch "$D/wd_up"\nw=0\n'
            'while [ ! -e "$D/steps_done" ] && kill -0 "$(cat "$D/pid" 2>/dev/null)" 2>/dev/null && [ "$w" -lt 300 ]; do\n'
            '  sleep 1; w=$((w+1))\ndone\n'
            f'T={timeout}\n'
            'i=0\nwhile [ "$i" -lt "$T" ] && [ ! -d "$D/decided" ]; do echo "$i" > "$D/wd_i"; sleep 1; i=$((i+1)); done\n'
            '[ -d "$D/decided" ] && exit 0\nsh "$D/revert.sh"\n')


def _find_dir(op_id: str) -> str:
    return f'ID={op_id}\nD=/tmp/edt-net-{op_id}\n[ -d /run/edt-net-{op_id} ] && D=/run/edt-net-{op_id}\n'


def _check_id(op_id: str) -> str:
    if not _ID_RE.match(op_id):
        raise NetctlError(_T("Некоректний ідентифікатор операції"))
    return op_id


def _write_script(name: str, body: str) -> str:
    return f'{{ echo "D=$D"; printf \'%s\\n\' {shlex.quote(body)}; }} > "$D/{name}"\n'


# ---------------------------------------------------------------- захищене застосування

@dataclass(frozen=True)
class Guarded:
    """Результат build_guarded. НЕ ЛОГУВАТИ command/script/stdin (можуть містити секрети).
    Запуск: runner(command, True, stdin) — stdin = None, якщо секретів немає (тоді runner(command, True))."""
    op_id: str
    script: str
    command: str
    stdin: str | None = field(default=None, repr=False)
    secrets: tuple[str, ...] = field(default=(), repr=False)


def build_guarded(steps: Sequence[str | Cmd], backend: str = "nm", timeout: int = TIMEOUT_DEFAULT,
                  ifname: str | None = None, op_id: str | None = None, checkpoint: bool = True) -> Guarded:
    """Збирає скрипт «бекап → watchdog → (checkpoint) → кроки». steps — команди nm/wpa (str або Cmd із секретами);
    кожен крок виконується окремо, вивід: `EDT_ID=…`, `EDT_MODE=cp|file`, `EDT_STEP <n> ok|fail`.
    Усі кроки невдалі → автоматичний відкат + `EDT_ABORT allfailed`. Інші причини: notroot, dir, nobackup,
    nowatchdog (див. parse_guarded). backend: 'nm' | 'wpa' (для wpa потрібен ifname). timeout: 15..600 с.
    checkpoint=False — лише файловий механізм (напр., Capabilities.checkpoint_ok == False)."""
    if backend not in ("nm", "wpa"):
        raise NetctlError(_T("Невідомий бекенд мережі"))
    if not TIMEOUT_MIN <= int(timeout) <= TIMEOUT_MAX:
        raise NetctlError(_T("Тайм-аут відкату має бути від 15 до 600 секунд"))
    if backend == "wpa" and not ifname:
        raise NetctlError(_T("Некоректне ім'я інтерфейсу"))
    if ifname is not None:
        check_ifname(ifname)
    if not steps or any(not (s.body if isinstance(s, Cmd) else s).strip() for s in steps):
        raise NetctlError(_T("Порожня команда"))
    timeout = int(timeout)
    oid = _check_id(op_id or _secrets.token_hex(8))
    n_steps = len(steps)

    all_secrets: list[str] = []
    step_txt: list[str] = []
    for i, st in enumerate(steps, 1):
        if isinstance(st, Cmd):
            assign = ""
            for j, sec in enumerate(st.secrets, 1):
                all_secrets.append(sec)
                assign += f'S{j}="$G{len(all_secrets)}"; '
            body = assign + st.body
        else:
            body = st
        step_txt.append(f'if [ -d "$D/decided" ]; then echo "EDT_STEP {i} skip"\n'
                        f'elif (\n{body}\n); then echo "EDT_STEP {i} ok"; '
                        f'else echo "EDT_STEP {i} fail"; fails=$((fails+1)); fi\n')
    reads = "".join(f"IFS= read -r G{k}\n" for k in range(1, len(all_secrets) + 1))
    nonce = _secrets.token_hex(8)
    head_in = stdin_head(nonce) if all_secrets else ""

    out = [f"export LC_ALL=C\n{head_in}{reads}exec </dev/null\ntrap '' HUP PIPE\numask 077\n",
           '[ "$(id -u)" = 0 ] || { echo "EDT_ABORT notroot"; exit 1; }\n',
           "find /tmp /run -maxdepth 1 -name 'edt-net-*' -mmin +1440 -exec rm -rf {} \\; 2>/dev/null\n",
           f'ID={oid}\nD=/tmp/edt-net-$ID\nif [ -d /run ] && [ -w /run ]; then D=/run/edt-net-$ID; fi\n',
           'mkdir -m 700 "$D" || { echo "EDT_ABORT dir"; exit 1; }\n',
           'echo "EDT_ID=$ID"\necho $$ > "$D/pid"\necho file > "$D/mode"\n',
           f'echo {timeout} > "$D/T"\n']
    if backend == "nm":
        out.append(_CP_LIB)
    out.append('abort() {\n  mkdir "$D/decided" 2>/dev/null && echo abort > "$D/decided/by"\n'
               '  if [ -e "$D/cp" ]; then cpcall CheckpointDestroy "$(cat "$D/cp")" >/dev/null 2>&1; fi\n'
               '  rm -rf "$D/conns" "$D/netplan" "$D/wpa.conf" "$D/active"\n  echo "EDT_ABORT $1"\n  exit 3\n}\n')
    out.append(_OVERLAP_GUARD)
    if backend == "nm":
        out.append(_NM_BACKUP)
    else:
        out.append(WPA_CONF_FIND + 'if [ -n "$wpaconf" ] && cp -a "$wpaconf" "$D/wpa.conf"; then echo "$wpaconf" > "$D/wpa.path"; fi\n'
                   '[ -s "$D/wpa.conf" ] || abort nobackup\n')
    out.append(_write_script("revert.sh", _revert_body(backend, ifname)))
    out.append(_write_script("watchdog.sh", _watchdog_body(timeout)))
    out.append('started=0\n'
               'if [ -d /run/systemd/system ] && command -v systemd-run >/dev/null 2>&1; then\n'
               '  systemd-run --quiet --collect --unit "edt-net-$ID" sh "$D/watchdog.sh" >/dev/null 2>&1 && started=1\nfi\n'
               'if [ "$started" = 0 ]; then\n'
               '  if command -v setsid >/dev/null 2>&1; then\n'
               '    setsid sh "$D/watchdog.sh" > "$D/log" 2>&1 < /dev/null &\n'
               '  else\n'
               '    ( trap \'\' HUP; exec sh "$D/watchdog.sh" ) < /dev/null > "$D/log" 2>&1 &\n'
               '  fi\nfi\n'
               'n=0\nwhile [ ! -e "$D/wd_up" ] && [ "$n" -lt 30 ]; do\n'
               '  if sleep 0.1 2>/dev/null; then n=$((n+1)); else sleep 1; n=$((n+10)); fi\ndone\n'
               '[ -e "$D/wd_up" ] || abort nowatchdog\n')
    if backend == "nm":
        if checkpoint:
            create_to = timeout + 180        # запас на виконання кроків; після кроків таймер перезапускається
            out.append(
                'pend=\ncase $(cat "$D/dbus" 2>/dev/null) in\n'
                '  busctl) pend=$(busctl get-property --system $NMD $NMP $NMD Checkpoints 2>/dev/null) ;;\n'
                '  gdbus) pend=$(gdbus call --system --dest $NMD --object-path $NMP '
                '--method org.freedesktop.DBus.Properties.Get $NMD Checkpoints 2>/dev/null) ;;\n'
                'esac\n'
                'case $pend in "ao 0"|\'(<@ao []>,)\'|\'(<[]>,)\'|"") ;; *) abort pending ;; esac\n')
            out.append(
                'cp=\ncase $(cat "$D/dbus" 2>/dev/null) in\n'
                f'  busctl) cp=$(busctl call --system $NMD $NMP $NMD CheckpointCreate aouu 0 {create_to} 6 2>/dev/null'
                ' | sed -n \'s/^o "\\(.*\\)"$/\\1/p\') ;;\n'
                f'  gdbus) cp=$(gdbus call --system --dest $NMD --object-path $NMP --method $NMD.CheckpointCreate \'[]\' {create_to} 6'
                ' 2>/dev/null | sed -n "s|.*\'\\(/[^\']*\\)\'.*|\\1|p") ;;\nesac\n'
                'case $cp in /org/freedesktop/NetworkManager/Checkpoint/[0-9]*) echo "$cp" > "$D/cp"; echo cp > "$D/mode" ;; esac\n')
        out.append('if [ "$(cat "$D/mode")" != cp ] && [ ! -e "$D/has_conns" ] && [ ! -e "$D/has_netplan" ]; then abort nobackup; fi\n'
                   'nmcli() { command nmcli -w 45 "$@"; }\n')
    out.append('echo "EDT_MODE=$(cat "$D/mode")"\nfails=0\n')
    out.extend(step_txt)
    if backend == "nm":
        out.append(f'if [ "$(cat "$D/mode")" = cp ] && [ ! -d "$D/decided" ]; then\n'
                   f'  cpcall CheckpointAdjustRollbackTimeout "$(cat "$D/cp")" {timeout + 30} >/dev/null 2>&1 || echo "EDT_WARN adjust"\nfi\n')
    out.append('touch "$D/steps_done"\n')        # після adjust: відлік сторожа (і left= у build_status) — звідси
    out.append(f'if [ "$fails" -ge {n_steps} ]; then sh "$D/revert.sh"; echo "EDT_ABORT allfailed"; exit 4; fi\n')
    script = "".join(out)
    stdin = stdin_payload(nonce, all_secrets) if all_secrets else None
    return Guarded(oid, script, sh_c(script, keep_stdin=True), stdin, tuple(all_secrets))


def build_confirm(op_id: str) -> str:
    """Підтвердити зміни (скасовує відкат; sudo). Друкує EDT_CONFIRMED | EDT_REVERTED | EDT_REVERTING | EDT_BUSY |
    EDT_UNKNOWN. У режимі cp — CheckpointDestroy; якщо він не вдався (NM уже відкотив) → відокремлений файловий
    відкат радіо та EDT_REVERTING (результат — через build_status)."""
    return sh_c(
        _find_dir(_check_id(op_id)) + '[ -d "$D" ] || { echo EDT_UNKNOWN; exit 0; }\n' + "trap '' HUP PIPE\n" + _CP_LIB
        + 'if mkdir "$D/decided" 2>/dev/null; then\n'
        '  echo confirming > "$D/decided/by"\n'
        '  if [ "$(cat "$D/mode" 2>/dev/null)" = cp ]; then\n'
        '    if ! cpcall CheckpointDestroy "$(cat "$D/cp")" >/dev/null 2>&1; then\n'
        '      echo revert > "$D/decided/by"\n' + _detached_revert() + '      echo EDT_REVERTING\n      exit 0\n    fi\n'
        '  fi\n'
        '  echo confirm > "$D/decided/by"\n'
        '  touch "$D/confirmed"\n  rm -rf "$D/conns" "$D/netplan" "$D/wpa.conf" "$D/active"\n  echo EDT_CONFIRMED\n'
        'else\n' + _DECIDED_STATE + 'fi\n')


def build_revert_now(op_id: str) -> str:
    """Відкотити негайно (sudo): рішення фіксується атомарно, а сам відкат іде відокремлено від SSH-каналу.
    Друкує EDT_REVERTING (відкат запущено — результат через build_status) | EDT_REVERTED | EDT_CONFIRMED |
    EDT_BUSY (рішення вже ухвалене) | EDT_UNKNOWN."""
    return sh_c(
        _find_dir(_check_id(op_id)) + '[ -d "$D" ] || { echo EDT_UNKNOWN; exit 0; }\n' + "trap '' HUP PIPE\n"
        + 'if mkdir "$D/decided" 2>/dev/null; then\n'
        '  echo revert > "$D/decided/by"\n' + _detached_revert() + '  echo EDT_REVERTING\n'
        'else\n' + _DECIDED_STATE + 'fi\n')


def build_status(op_id: str) -> str:
    """Статус операції (sudo): pending | confirmed | reverting | reverted | aborted | unknown.
    Для pending додатково `left=<с>` — скільки лишилось до відкату за лічильником сторожа на платі
    (`left=wait` — кроки ще виконуються, відлік не почався) і `wd=dead`, якщо сторож уже не працює
    (автоматичного відкату не буде). `confirming` (підтвердження ще триває) — теж pending."""
    return sh_c(
        _find_dir(_check_id(op_id)) + '[ -d "$D" ] || { echo unknown; exit 0; }\n'
        'if [ -d "$D/decided" ]; then\n'
        '  case $(cat "$D/decided/by" 2>/dev/null) in\n'
        '    confirm) echo confirmed ;;\n'
        '    revert) if [ -e "$D/reverted" ]; then echo reverted; else echo reverting; fi ;;\n'
        '    abort) echo aborted ;;\n    *) echo pending ;;\n  esac\n'
        'else\n'
        '  echo pending\n'
        '  if [ -e "$D/steps_done" ] && [ -s "$D/T" ]; then\n'
        '    i=$(cat "$D/wd_i" 2>/dev/null); case $i in \'\'|*[!0-9]*) i=0 ;; esac\n'
        '    t=$(cat "$D/T" 2>/dev/null); case $t in \'\'|*[!0-9]*) t=0 ;; esac\n'
        '    echo "left=$((t - i))"\n'
        '  else echo left=wait; fi\n'
        '  if [ -e "$D/wd_up" ] && ! kill -0 "$(cat "$D/wd_pid" 2>/dev/null)" 2>/dev/null; then echo wd=dead; fi\n'
        'fi\n')


_STATUSES = ("pending", "confirmed", "reverting", "reverted", "aborted", "unknown")


def status_token(out: str) -> str:
    """Статус із виводу build_status або "" — якщо токена немає (обрив, помилка sudo/shell)."""
    for line in reversed(strip_ansi(out).strip().splitlines()):
        if line.strip() in _STATUSES:
            return line.strip()
    return ""


def parse_status(out: str) -> str:
    """→ pending | confirmed | reverting | reverted | aborted | unknown."""
    return status_token(out) or "unknown"


def parse_left(out: str) -> int | None:
    """`left=N` із build_status → секунд до відкату (≥ 0); None — відлік ще не почався або значення немає."""
    m = re.search(r"(?m)^left=(-?\d+)\s*$", strip_ansi(out))
    return max(0, int(m.group(1))) if m else None


_DECISIONS = (("EDT_CONFIRMED", "confirmed"), ("EDT_REVERTING", "reverting"), ("EDT_REVERTED", "reverted"),
              ("EDT_BUSY", "busy"), ("EDT_UNKNOWN", "unknown"))


def watchdog_dead(out: str) -> bool:
    """build_status повідомив `wd=dead`: операція не вирішена, а сторожа на платі вже немає."""
    return re.search(r"(?m)^wd=dead\s*$", strip_ansi(out)) is not None


def decision_token(out: str) -> str:
    """Підсумок build_confirm/build_revert_now або "" — якщо токена немає (обрив, помилка sudo/shell)."""
    t = strip_ansi(out)
    for tok, res in _DECISIONS:
        if tok in t:
            return res
    return ""


def parse_decision(out: str) -> str:
    """Підсумок build_confirm/build_revert_now → 'confirmed' | 'reverting' | 'reverted' | 'busy' | 'unknown'."""
    return decision_token(out) or "unknown"


@dataclass
class GuardedOutcome:
    op_id: str = ""
    mode: str = ""                      # cp | file
    failed: list[int] = field(default_factory=list)
    abort: str = ""                     # notroot | dir | nobackup | nowatchdog | allfailed
    reverted: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def applied(self) -> bool:
        """Зміни застосовано і чекають підтвердження."""
        return bool(self.op_id) and not self.abort and not self.reverted


def abort_message(reason: str) -> str:
    """Людський текст причини EDT_ABORT (GuardedOutcome.abort)."""
    return {
        "stdin": _T("Не вдалося передати секрети скрипту (stdin) — зміни не застосовано"),
        "notroot": _T("Потрібні права root (sudo) — зміни не застосовано"),
        "dir": _T("Не вдалося створити службовий каталог — зміни не застосовано"),
        "nobackup": _T("Не вдалося зробити резервну копію налаштувань — зміни не застосовано"),
        "nowatchdog": _T("Не вдалося запустити сторожа відкату — зміни не застосовано"),
        "pending": _T("Інша зміна мережі очікує підтвердження — зміни не застосовано"),
        "allfailed": _T("Усі кроки завершились помилкою — виконано відкат"),
    }.get(reason, reason)


def parse_guarded(out: str) -> GuardedOutcome:
    """Розбір виводу build_guarded-скрипта."""
    r = GuardedOutcome()
    for raw in strip_ansi(out).splitlines():
        line = raw.strip()
        m = re.match(r"^EDT_STEP (\d+) fail$", line)
        if m:
            r.failed.append(int(m.group(1)))
        elif line.startswith("EDT_ID="):
            r.op_id = line.split("=", 1)[1]
        elif line.startswith("EDT_MODE="):
            r.mode = line.split("=", 1)[1]
        elif line.startswith("EDT_ABORT "):
            r.abort = line.split(None, 1)[1]
        elif line == "EDT_REVERTED":
            r.reverted = True
        elif line.startswith("EDT_WARN "):
            r.warnings.append(line.split(None, 1)[1])
    return r
