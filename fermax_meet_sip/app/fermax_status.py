"""
Estado de los servidores de Fermax MEET.

Lee la página de estado pública (https://status-es-meetme.fermax.io/, basada en
Staytus) y saca, sin librerías externas, el estado global y el de cada servicio
por región. Se muestra en el panel del add-on.
"""

import re

STATUS_URL = "https://status-es-meetme.fermax.io/"
# UA de navegador: la página devuelve vacío a clientes "no navegador"
_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120 Safari/537.36")

_CLUSTER = re.compile(
    r"<section class='cluster cluster--(?P<cls>[a-z]+)'>(?P<body>.*?)</section>",
    re.S)
_TITLE = re.compile(r"<h2 class='cluster__title'>(?P<t>.*?)</h2>", re.S)
_ITEM = re.compile(
    r"serviceStatusTag--(?P<st>[a-z]+)\"[^>]*>(?P<stxt>[^<]*)</span>.*?"
    r"<p class='serviceList__name'>\s*(?P<name>[^<\n]+?)\s*(?:<span|</p>)",
    re.S)


def _clean(s):
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_status(html):
    """Devuelve dict: overall ('ok'|'issue'), overall_text y clusters."""
    clusters = []
    worst = "ok"
    for m in _CLUSTER.finditer(html):
        cls = m.group("cls")
        body = m.group("body")
        tm = _TITLE.search(body)
        title = _clean(tm.group("t")) if tm else "Servicios"
        services = []
        for im in _ITEM.finditer(body):
            st = im.group("st")
            services.append({
                "name": _clean(im.group("name")),
                "status": st,                       # ok / warning / down / ...
                "status_text": _clean(im.group("stxt")) or st,
            })
            if st != "ok":
                worst = st
        if cls != "ok":
            worst = cls
        clusters.append({"title": title, "status": cls, "services": services})
    overall = "ok" if worst == "ok" else "issue"
    return {
        "overall": overall,
        "overall_text": "Todos los servicios operativos" if overall == "ok"
                        else "Hay incidencias en Fermax MEET",
        "clusters": clusters,
        "url": STATUS_URL,
    }


async def fetch_status(session, timeout=15):
    """Descarga y parsea el estado. `session` es un aiohttp.ClientSession."""
    async with session.get(STATUS_URL, headers={"User-Agent": _UA},
                           timeout=timeout) as r:
        html = await r.text()
    data = parse_status(html)
    data["ok_http"] = True
    return data
