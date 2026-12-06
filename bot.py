#!/usr/bin/env python3
"""Avisa por Discord (webhook) de anuncios nuevos en Plaza y Codomo (Eindhoven).

Solo usa la libreria estandar. Ejecutar cada pocos minutos (cron / systemd / GitHub Actions).

Uso:
  python bot.py            # revisa y avisa de lo nuevo
  python bot.py --debug    # imprime lo que encuentra en cada fuente, sin avisar ni guardar
"""
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
CITY = os.environ.get("CITY", "Eindhoven")
STATE_FILE = Path(os.environ.get("STATE_FILE", Path(__file__).with_name("state.json")))
UA = "Mozilla/5.0 (personal housing alert bot)"

# --- Codomo: ajusta estos dos valores tras mirar la pagina de anuncios (ver README) ---
CODOMO_URL = os.environ.get("CODOMO_URL") or "https://codomo.eu/en"
CODOMO_LINK_PATTERN = os.environ.get("CODOMO_LINK_PATTERN") or r"/en/[^\"'#?]*(?:rent|apartment|property|listing)[^\"'#?]*"


def http(url, data=None, headers=None):
    h = {"User-Agent": UA}
    h.update(headers or {})
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- Plaza
def _plaza_request(extra):
    return http(
        "https://plaza.newnewnew.space/portal/object/frontend/getallobjects/format/json",
        data=extra,
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
    )


def _place(it, field):
    v = it.get(field)
    v = v.get("name") if isinstance(v, dict) else v
    return str(v or "").strip()


def fetch_plaza():
    """API JSON que usa la propia web de Plaza (plaza.newnewnew.space)."""
    debug = "--debug" in sys.argv
    by_id = {}
    # Se prueba la peticion normal y otra pidiendo mas resultados; se juntan sin duplicar.
    for label, extra in (("normal", {}), ("limit=1000", {"limit": 1000})):
        try:
            payload = json.loads(_plaza_request(extra))
        except Exception as e:
            if debug:
                print(f"[Plaza][diag] peticion {label} fallo: {e}")
            continue
        items = payload if isinstance(payload, list) else payload.get("result") or payload.get("data") or []
        if debug:
            cities = sorted({_place(i, "city") for i in items})
            print(f"[Plaza][diag] peticion {label}: {len(items)} anuncios. Ciudades: {cities}")
        for it in items:
            by_id[it.get("id") or it.get("urlKey")] = it
    if debug:
        print(f"[Plaza][diag] total tras juntar: {len(by_id)} anuncios")

    out = []
    for it in by_id.values():
        place = " ".join(_place(it, f) for f in ("city", "municipality", "regio", "neighborhood")).lower()
        if CITY.lower() not in place:
            continue
        key = it.get("urlKey") or it.get("id")
        street = " ".join(str(x) for x in (it.get("street"), it.get("houseNumber")) if x)
        rent = it.get("totalRent") or it.get("netRent")
        area = it.get("areaDwelling")
        bits = [b for b in (f"EUR {rent}" if rent else None, f"{area} m2" if area else None) if b]
        out.append({
            "id": f"plaza:{it.get('id') or key}",
            "title": street or str(key),
            "url": f"https://plaza.newnewnew.space/en/availables-places/living-place/details/{key}",
            "info": " - ".join(bits),
        })
    return out


# ---------------------------------------------------------------- Codomo
class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href:
            self._text.append(data.strip())

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join(t for t in self._text if t)))
            self._href = None


def fetch_codomo():
    """Generico: detecta enlaces a fichas de anuncio en CODOMO_URL con CODOMO_LINK_PATTERN."""
    html = http(CODOMO_URL)
    p = _Links()
    p.feed(html)
    rx = re.compile(CODOMO_LINK_PATTERN)
    seen, out = set(), []
    for href, text in p.links:
        url = urllib.parse.urljoin(CODOMO_URL, href).split("#")[0]
        if url.rstrip("/") == CODOMO_URL.rstrip("/") or not rx.search(url) or url in seen:
            continue
        seen.add(url)
        out.append({"id": f"codomo:{url}", "title": text or url.rsplit("/", 1)[-1], "url": url, "info": ""})
    return out


SOURCES = {"Plaza": fetch_plaza, "Codomo": fetch_codomo}


# ---------------------------------------------------------------- Discord / estado
def notify(source, item):
    msg = {"embeds": [{
        "title": f"Nuevo en {source}: {item['title']}"[:250],
        "url": item["url"],
        "description": item["info"] or "Anuncio nuevo",
        "color": 0x2ECC71,
    }]}
    req = urllib.request.Request(WEBHOOK, data=json.dumps(msg).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    urllib.request.urlopen(req, timeout=30).read()


def main():
    debug = "--debug" in sys.argv
    if not debug and not WEBHOOK:
        sys.exit("Falta la variable DISCORD_WEBHOOK_URL")
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else None
    first_run = state is None
    seen = set(state or [])
    for name, fn in SOURCES.items():
        try:
            items = fn()
        except Exception as e:  # una fuente caida no debe parar la otra
            print(f"[{name}] error: {e}", file=sys.stderr)
            continue
        print(f"[{name}] {len(items)} anuncios encontrados")
        for it in items:
            if debug:
                print("  ", it["title"], "|", it["info"], "|", it["url"])
            elif it["id"] not in seen:
                seen.add(it["id"])
                if not first_run:  # la primera vez solo se memoriza lo que ya existe
                    notify(name, it)
    if not debug:
        STATE_FILE.write_text(json.dumps(sorted(seen), indent=1))
        if first_run:
            print("Primera ejecucion: anuncios existentes guardados, sin avisos.")


if __name__ == "__main__":
    main()
