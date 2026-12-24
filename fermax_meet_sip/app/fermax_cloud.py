"""
Cliente de la nube de Fermax MEET (meetmestream.fermax.io).

Reproduce lo que hace la app oficial MeetMe (motor Linphone + backend REST):
  1) login con email + contraseña  -> accessToken
  2) lista de "homes" (viviendas/licencias) -> credenciales SIP de cada una
  3) (futuro) abrir puerta por REST: POST sobre el homeId

Endpoints descubiertos en la app v2.3.4:
  POST  /meetme-user/api/v1/user/login     {email, password} -> {accessToken, refreshToken, ...}
  POST  /meetme-user/api/v1/user/refresh   {refreshToken}    -> {accessToken, ...}
  GET   /meetme-home/api/v1/homes/         (Bearer)          -> [ { ...credenciales SIP... } ]
  GET   /meetme-home/api/v1/home/          (Bearer)
  POST  /meetme-user/api/v1/device         (Bearer)          registro push (no imprescindible aquí)

Como los nombres exactos de los campos pueden variar, este módulo es DEFENSIVO:
busca las claves por varias variantes y, en modo discovery, devuelve la estructura
con los secretos ocultos para poder afinar.
"""

import json

try:
    import aiohttp
except Exception:  # pragma: no cover
    aiohttp = None

DEFAULT_BASE = "https://meetmestream.fermax.io"
UA = "MeetMe/2.3.4 (HomeAssistant; interoperabilidad)"

LOGIN_PATH = "/meetme-user/api/v1/user/login"
REFRESH_PATH = "/meetme-user/api/v1/user/refresh"
HOMES_PATHS = ["/meetme-home/api/v1/homes/", "/meetme-home/api/v1/home/"]


def _first(d, *keys, default=None):
    if not isinstance(d, dict):
        return default
    low = {k.lower(): v for k, v in d.items()}
    for k in keys:
        if k.lower() in low and low[k.lower()] not in (None, ""):
            return low[k.lower()]
    return default


def _find_str(obj, names):
    """Busca recursivamente la primera CADENA no vacía cuya clave esté en names."""
    low = [n.lower() for n in names]
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in low and isinstance(v, str) and v:
                return v
        for v in obj.values():
            r = _find_str(v, names)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_str(v, names)
            if r:
                return r
    return None


def extract_token(js):
    """Saca el accessToken de la respuesta de login (puede venir anidado, p.ej.
    {"token": {"accessToken": ...}})."""
    access = (_find_str(js, ["accessToken", "access_token"])
              or _find_str(js, ["jwt", "idToken", "token"]))
    refresh = _find_str(js, ["refreshToken", "refresh_token"])
    return access, refresh


def _as_list(js):
    if isinstance(js, list):
        return js
    if isinstance(js, dict):
        for k in ("data", "homes", "items", "results", "content"):
            if isinstance(js.get(k), list):
                return js[k]
        # a veces un único objeto
        return [js]
    return []


def extract_sip_account(home):
    """De un objeto 'home' de MeetMe saca la cuenta SIP. Campos reales observados:
    sipLicense (usuario), realm (dominio), ha1 (digest precalculado), password.
    Devuelve None si no hay usuario ni forma de autenticar."""
    if not isinstance(home, dict):
        return None
    cred = None
    for k in ("credentials", "sipCredentials", "sip", "sipAccount"):
        v = home.get(k) or home.get(k.capitalize())
        if isinstance(v, dict):
            cred = v
            break
    src = cred or home

    user = _first(src, "sipLicense", "username", "sipUsername", "sip_user", "login")
    if isinstance(user, dict):
        user = None
    pw = _first(src, "password", "pass", "sipPassword", "sip_pass", "secret")
    ha1 = _first(src, "ha1")
    domain = _first(src, "realm", "domain", "sipDomain", default="sip.fermax.com")
    proxy = _first(src, "proxyDomain", "proxy", "outboundProxy", "host", "server",
                   default=domain)
    port = _first(src, "port", default=None)
    typ = str(_first(src, "transport", default="tls")).lower()

    # proxy puede venir como "sip.fermax.com:4443" o "tls:sip.fermax.com:4443"
    transport = "tls"
    server = proxy
    if isinstance(proxy, str):
        p = proxy
        for pref in ("sips:", "sip:", "tls://", "tcp://", "udp://"):
            if p.lower().startswith(pref):
                if "udp" in pref:
                    transport = "udp"
                p = p[len(pref):]
                break
        if ":" in p and p.rsplit(":", 1)[1].isdigit():
            server, pport = p.rsplit(":", 1)
            port = port or int(pport)
        else:
            server = p
    if typ in ("udp", "tcp", "tls"):
        transport = "tls" if typ == "tcp" else typ
    if not port:
        port = 4443 if transport == "tls" else 5060

    if not user or (pw is None and not ha1):
        return None
    name = _first(home, "tag", "name", "alias", "homeName", default=str(user))
    home_id = _first(home, "uuid", "homeId", "id", "home_id", "HomeId")
    return {
        "name": str(name),
        "sip_user": str(user),
        "sip_pass": "" if pw is None else str(pw),
        "ha1": str(ha1) if ha1 else "",
        "domain": str(domain),
        "realm": str(domain),
        "server": str(server),
        "port": int(port),
        "transport": transport,
        "home_id": home_id,
    }


def redact(obj, _depth=0):
    """Copia de la estructura con secretos ocultos, para discovery seguro."""
    SECRET = ("password", "pass", "token", "secret", "accesstoken", "refreshtoken",
              "jwt", "authorization", "voiptoken", "pushtoken", "apikey",
              "ha1", "session_state", "sessionstate")
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if any(s in k.lower() for s in SECRET) and isinstance(v, (str, int)):
                sv = str(v)
                out[k] = f"<{len(sv)} chars>"
            else:
                out[k] = redact(v, _depth + 1)
        return out
    if isinstance(obj, list):
        return [redact(v, _depth + 1) for v in obj[:10]]
    if isinstance(obj, str) and len(obj) > 80:
        return obj[:80] + "…"
    return obj


async def login_and_discover(base, email, password, verify_tls, logger):
    """Devuelve (accounts, discovery) donde accounts es lista de dicts SIP y
    discovery es la estructura (sin secretos) para depurar."""
    if aiohttp is None:
        logger("error", "aiohttp no disponible")
        return [], {}
    import ssl as _ssl
    ssl_ctx = None
    if not verify_tls:
        ssl_ctx = _ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = _ssl.CERT_NONE
    base = base.rstrip("/")
    headers = {"User-Agent": UA, "Accept": "application/json",
               "Content-Type": "application/json"}
    timeout = aiohttp.ClientTimeout(total=25)
    connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as s:
        # --- login ---
        try:
            async with s.post(base + LOGIN_PATH,
                              data=json.dumps({"email": email, "password": password}),
                              headers=headers) as r:
                txt = await r.text()
                if r.status not in (200, 201):
                    logger("error", f"Login HTTP {r.status}: {txt[:200]}")
                    return [], {"login_status": r.status, "body": txt[:300]}
                js = json.loads(txt)
        except Exception as e:
            logger("error", f"Login falló: {e}")
            return [], {"error": str(e)}
        access, refresh = extract_token(js)
        login_struct = {"login_keys": list(js.keys()) if isinstance(js, dict) else None,
                        "login_redacted": redact(js)}
        if not access:
            logger("error", "Login OK pero no encuentro accessToken; revisa discovery")
            return [], login_struct
        token_type = _find_str(js, ["tokenType", "token_type"]) or "Bearer"
        logger("info", f"Login OK; token tipo={token_type} "
                       f"({access[:6]}…{access[-4:]} len={len(access)})")

        # --- Bearer es correcto; descubrimiento en pasos: user -> casas -> credenciales ---
        base_h = dict(headers)
        base_h.pop("Content-Type", None)  # GET sin body
        base_h["Authorization"] = f"Bearer {access}"

        async def _get(path):
            try:
                async with s.get(base + path, headers=base_h) as r:
                    t = await r.text()
                    try:
                        js2 = json.loads(t) if t.strip() else None
                    except Exception:
                        js2 = {"_raw": t[:300]}
                    return r.status, js2, t
            except Exception as e:
                return -1, {"_err": str(e)}, str(e)

        def _err_snip(status, body):
            """Para 4xx devuelve el 'detail'/mensaje del error (truncado)."""
            if status == 200:
                return ""
            try:
                j = json.loads(body) if body and body.strip().startswith("{") else None
                if isinstance(j, dict):
                    msg = j.get("detail") or j.get("message") or j.get("error") or ""
                    if msg:
                        return " :: " + str(msg)[:200]
            except Exception:
                pass
            return " :: " + body[:160].replace("\n", " ") if body else ""

        attempts = []
        samples = {}

        # 1) usuario -> uuid
        st, user, _b = await _get("/meetme-user/api/v1/user")
        attempts.append(f"/meetme-user/api/v1/user -> {st}")
        uuid = None
        if isinstance(user, dict):
            uuid = user.get("uuid") or user.get("id")

        # 2) listado de casas: /home/user?userid=<uuid del usuario>  (param en minúscula)
        home_candidates = []
        if uuid:
            home_candidates += [
                f"/meetme-home/api/v1/home/user?userid={uuid}",
                f"/meetme-home/api/v1/home/user?userid={uuid}&page=0&size=50",
            ]
        home_candidates.append("/meetme-home/api/v1/home/user")  # control (dará 400)

        homes = []
        homes_path = None
        for path in home_candidates:
            st, js2, body = await _get(path)
            attempts.append(f"{path} -> {st}{_err_snip(st, body)}")
            if st == 200 and js2 is not None:
                lst = _as_list(js2)
                if lst:
                    homes = lst
                    homes_path = path
                    samples[path] = redact(js2)
                    break

        # 3) credenciales SIP: del propio home o de un endpoint de credenciales
        accounts = []
        cred_attempts = []

        def _home_id(h):
            return _first(h, "homeId", "id", "home_id", "HomeId")

        for h in homes:
            acc = extract_sip_account(h)
            if acc:
                accounts.append(acc)
                continue
            hid = _first(h, "uuid", "homeId", "id", "home_id", "HomeId")
            if not hid:
                continue
            for cpath in [
                f"/meetme-home/api/v1/home?uuid={hid}",
                f"/meetme-home/api/v1/home/{hid}/credentials",
                f"/meetme-home/api/v1/home/credentials?uuid={hid}",
                f"/meetme-license/api/v1/credentials?uuid={hid}",
                f"/meetme-license/api/v1/credentials?homeId={hid}",
                f"/meetme-home/api/v1/credentials?uuid={hid}",
            ]:
                st, js2, body = await _get(cpath)
                cred_attempts.append(f"{cpath} -> {st}{_err_snip(st, body)}")
                if st == 200 and js2 is not None:
                    samples[cpath] = redact(js2)
                    found = False
                    for item in _as_list(js2):
                        a = extract_sip_account(item)
                        if a:
                            accounts.append(a)
                            found = True
                    if found:
                        break

        discovery = {
            "login_ok": True,
            "token_type": token_type,
            "uuid_found": bool(uuid),
            "homes_path": homes_path,
            "home_count": len(homes),
            "attempts": attempts,
            "cred_attempts": cred_attempts,
            "sip_accounts_found": len(accounts),
            "samples_redacted": samples,
        }
        if not accounts:
            discovery.update(login_struct)
            logger("warn", f"Casas: {len(homes)}; sin credenciales SIP aún (revisa discovery)")
        else:
            logger("info", f"Credenciales SIP encontradas: {len(accounts)}")
        return accounts, discovery
