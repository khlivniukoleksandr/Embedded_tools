"""ONVIF без сторонніх бібліотек: пошук IP-камер (WS-Discovery, multicast 239.255.255.250:3702) і отримання
RTSP-адреси потоку (GetCapabilities → GetProfiles → GetStreamUri, авторизація WS-UsernameToken digest)."""
from core.i18n import _T, _TF
import base64
import datetime
import hashlib
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

MCAST = ("239.255.255.250", 3702)

PROBE = """<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<e:Header><w:MessageID>uuid:{id}</w:MessageID><w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To><w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>"""


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _find_all(root, name):
    return [el for el in root.iter() if _local(el.tag) == name]


def _text(root, name, default=""):
    for el in root.iter():
        if _local(el.tag) == name and el.text:
            return el.text.strip()
    return default


def parse_probe_match(xml_bytes, addr=""):
    """ProbeMatch → dict(xaddrs, name, hardware, ip) або None."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    if not _find_all(root, "ProbeMatch"):
        return None
    xaddrs = _text(root, "XAddrs").split()
    scopes = urllib.parse.unquote(_text(root, "Scopes")).split()
    name = next((s.split("/name/", 1)[1] for s in scopes if "/name/" in s), "")
    hw = next((s.split("/hardware/", 1)[1] for s in scopes if "/hardware/" in s), "")
    ip = addr
    for x in xaddrs:
        h = urllib.parse.urlsplit(x).hostname
        if h and ":" not in h:
            ip = h
            break
    return {"xaddrs": xaddrs, "name": name.replace("_", " "), "hardware": hw.replace("_", " "), "ip": ip}


def discover(timeout=3.0):
    """→ [dict(xaddrs, name, hardware, ip)] камер, що відповіли на WS-Discovery Probe."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    s.settimeout(0.3)
    found = {}
    try:
        s.bind(("", 0))
        msg = PROBE.format(id=uuid.uuid4()).encode()
        for _ in range(2):
            s.sendto(msg, MCAST)
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = s.recvfrom(65535)
            except socket.timeout:
                continue
            m = parse_probe_match(data, addr[0])
            if m and m["ip"] not in found:
                found[m["ip"]] = m
    finally:
        s.close()
    return list(found.values())


# ------------------------------------------------------------------ SOAP
def security_header(user, password, created=None, nonce=None):
    if not user:
        return ""
    nonce = nonce or os.urandom(16)
    created = created or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return ('<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken>'
            f'<Username>{_esc(user)}</Username>'
            '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0'
            f'#PasswordDigest">{digest}</Password>'
            '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0'
            f'#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
            '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
            f'{created}</Created></UsernameToken></Security></s:Header>')


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def envelope(body, user="", password=""):
    return ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tt="http://www.onvif.org/ver10/schema">'
            f'{security_header(user, password)}<s:Body>{body}</s:Body></s:Envelope>')


class OnvifError(Exception):
    pass


def soap(url, body, user="", password="", timeout=5.0):
    data = envelope(body, user, password).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/soap+xml; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return ET.fromstring(r.read())
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        reason = re.search(r"<[^>]*Text[^>]*>([^<]+)<", text)
        if e.code in (400, 401) and ("auth" in text.lower() or "NotAuthorized" in text or e.code == 401):
            raise OnvifError(_T("Камера відхилила логін/пароль ONVIF. Перевірте облікові дані (часто окремий "
                                "користувач ONVIF у вебінтерфейсі камери) і що час на камері правильний.")) from e
        raise OnvifError(f"HTTP {e.code}: {reason.group(1) if reason else e.reason}") from e


def media_url(device_url, user="", password=""):
    root = soap(device_url, '<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>',
                user, password)
    for el in _find_all(root, "Media"):
        x = _text(el, "XAddr")
        if x:
            return x
    return device_url


def profiles(media, user="", password=""):
    """→ [(token, назва, w, h, кодек)]"""
    root = soap(media, "<trt:GetProfiles/>", user, password)
    out = []
    for p in _find_all(root, "Profiles"):
        tok = p.get("token", "")
        enc = next(iter(_find_all(p, "VideoEncoderConfiguration")), None)
        w = h = 0
        codec = ""
        if enc is not None:
            try:
                w, h = int(_text(enc, "Width", "0")), int(_text(enc, "Height", "0"))
            except ValueError:
                pass
            codec = _text(enc, "Encoding")
        out.append((tok, _text(p, "Name") or tok, w, h, codec))
    return out


def stream_uri(media, token, user="", password=""):
    body = ('<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>'
            '<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>'
            f'<trt:ProfileToken>{_esc(token)}</trt:ProfileToken></trt:GetStreamUri>')
    return _text(soap(media, body, user, password), "Uri")


def with_credentials(url, user, password):
    if not user:
        return url
    u = urllib.parse.urlsplit(url)
    host = u.hostname + (f":{u.port}" if u.port else "")
    cred = f"{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(password, safe='')}@"
    return urllib.parse.urlunsplit((u.scheme, cred + host, u.path, u.query, u.fragment))


def strip_credentials(url):
    u = urllib.parse.urlsplit(url)
    if not u.username:
        return url
    host = u.hostname + (f":{u.port}" if u.port else "")
    return urllib.parse.urlunsplit((u.scheme, host, u.path, u.query, u.fragment))


def resolve_streams(device_url, user="", password=""):
    """→ [(назва профілю, роздільність, кодек, rtsp-url без пароля)]"""
    media = media_url(device_url, user, password)
    res = []
    for tok, name, w, h, codec in profiles(media, user, password):
        try:
            uri = stream_uri(media, tok, user, password)
        except OnvifError:
            continue
        if uri:
            res.append((name, f"{w}x{h}" if w else "", codec, strip_credentials(uri)))
    if not res:
        raise OnvifError(_T("Камера не повернула жодного RTSP-потоку"))
    return res
