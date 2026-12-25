"""netctl — Qt-вільний бекенд керування Wi-Fi, Ethernet-пріоритетом та Bluetooth на Linux-хості.

Модулі: models (типи/валідатори/Cmd), detect (можливості хоста, rfkill), nm (nmcli), wpa (wpa_cli),
bt (bluetoothctl), safe (класифікація ризику та захищене застосування з відкатом; протокол — у docstring safe).
Модель виконання — models.Runner та models.run_cmd."""
from . import bt, detect, nm, runner, safe, wpa
from .models import (
    BtAdapter,
    BtDevice,
    Capabilities,
    Cmd,
    Ipv4Config,
    NetctlError,
    NmDevice,
    Result,
    RfkillState,
    Route,
    Runner,
    SavedConn,
    WifiAP,
    WpaNetwork,
    run_cmd,
    sh_c,
)

__all__ = [
    "BtAdapter", "BtDevice", "Capabilities", "Cmd", "Ipv4Config", "NetctlError", "NmDevice", "Result",
    "RfkillState", "Route", "Runner", "SavedConn", "WifiAP", "WpaNetwork", "bt", "detect", "nm", "run_cmd", "runner",
    "safe", "sh_c", "wpa",
]
