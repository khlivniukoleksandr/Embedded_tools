"""Підключення SSH, зокрема через проміжний сервер (jump host / bastion)."""
import paramiko


def _kwargs(p, timeout):
    kw = dict(hostname=p["host"], port=int(p.get("port", 22) or 22), username=p.get("username") or p.get("user", ""),
              timeout=timeout, banner_timeout=timeout, auth_timeout=timeout, look_for_keys=False, allow_agent=False)
    if p.get("auth_type") == "key":
        kw["key_filename"] = p.get("key_path", "")
    else:
        kw["password"] = p.get("password", "")
    return kw


def connect(target, jump=None, timeout=10):
    """target/jump: dict(host, port, username, auth_type, password, key_path). Повертає paramiko.SSHClient.
    Закриття клієнта закриває і з'єднання з jump-хостом."""
    jump_client = None
    client = None
    sock = None
    try:
        if jump:
            jump_client = paramiko.SSHClient()
            jump_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            jump_client.connect(**_kwargs(jump, timeout))
            tr = jump_client.get_transport()
            tr.set_keepalive(10)
            sock = tr.open_channel("direct-tcpip", (target["host"], int(target.get("port", 22) or 22)),
                                   ("127.0.0.1", 0), timeout=timeout)
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kw = _kwargs(target, timeout)
        if sock is not None:
            kw["sock"] = sock
        client.connect(**kw)
    except Exception:
        if client is not None:          # невдалий connect лишає відкритий транспорт/сокет
            try:
                client.close()
            except Exception:  # noqa: BLE001, S110 — помилка закриття не повинна підмінити виняток connect
                pass
        if jump_client:
            try:
                jump_client.close()
            except Exception:
                pass
        raise
    if jump_client is not None:
        orig_close = client.close

        def close():
            try:
                orig_close()
            finally:
                try:
                    jump_client.close()
                except Exception:
                    pass
        client.close = close
        client._jump_client = jump_client
    return client
