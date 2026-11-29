"""App Radar: avioes sobre a cidade, em lista (layout "status") ou mapa (layout "radar").

Fonte: adsb.lol (api.adsb.lol/v2/point/{lat}/{lon}/{raio_nm}), gratis e sem chave, 500 consultas/dia por IP,
dados sob licenca ODbL 1.0. O centro vem de RADAR_LAT/RADAR_LON (backend/.env) ou da cidade do clima
(data/geo.json, WEATHER_CITY); as coordenadas saem do PC arredondadas para 2 casas (~1 km).

Configuracao em backend/apps.json (tudo opcional):
  "radar": {"title": "Bit Radar", "radius_km": 50, "radius_options": [25, 50, 100, 200], "max_items": 6,
            "interval": 60, "low_alt_m": 1500, "near_km": 10}
- Na placa: botao com o raio (ex. "50 km") passa para o proximo de radius_options; botao "Cidade" abre a lista
  (cidade do clima + RADAR_CITIES do .env). A escolha fica em data/apps_state.json (fora do git).
- So consulta a API enquanto alguma placa esta com o radar aberto (App.visible) e nunca mais rapido
  do que o limite do servico permite (cabecalhos x-ratelimit-*; 429 respeita Retry-After).
- Lista: os aviões mais perto (voo; altitude, distancia e direcao). Tocar numa linha abre os detalhes.
- Mapa: posicoes ja projetadas (x/y de -1000 a 1000, norte para cima) e rumo; a placa so desenha.
- "alert": aviao baixo e perto (abaixo de low_alt_m e a menos de near_km) -> a placa pisca o LED.
"""
from __future__ import annotations

import json
import logging
import math
import ssl
import time
import urllib.error
import urllib.request

import truststore

from pathlib import Path

from .. import config
from .base import App

log = logging.getLogger("cyd.radar")
_CTX = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
API_URL = "https://api.adsb.lol/v2/point/{lat:.2f}/{lon:.2f}/{nm}"
FT = 0.3048
KT = 1.852
CARDINAIS = ["N", "NE", "L", "SE", "S", "SO", "O", "NO"]  # PT-BR: L = leste, O = oeste


def cardinal(deg: float | None) -> str:
    if deg is None:
        return "—"
    return CARDINAIS[int((deg % 360) / 45 + 0.5) % 8]


def offset_km(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """(leste, norte) em km a partir do centro (aproximacao plana, boa para algumas centenas de km)."""
    return (lon - lon0) * 111.32 * math.cos(math.radians(lat0)), (lat - lat0) * 110.574


def fmt_int(n: float) -> str:
    return f"{round(n):,}".replace(",", ".")


def fmt_alt(a: dict) -> str:
    alt = a.get("alt_baro")
    if alt == "ground":
        return "no solo"
    if not isinstance(alt, (int, float)):
        return "?"
    return f"{fmt_int(round(alt * FT, -1))} m"


def plane_name(a: dict) -> str:
    return (a.get("flight") or "").strip() or (a.get("r") or "").strip() or a.get("hex", "?").upper()


def _fetch(url: str, timeout: float = 10.0) -> tuple[dict, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "little-bit-pixel-radar/1.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
        return json.loads(r.read()), {k.lower(): v for k, v in r.headers.items()}


class RadarApp(App):
    id = "radar"
    name = "Bit Radar"

    def __init__(self, cfg: dict | None = None, center: tuple[float, float, str] | None = None,
                 cities: str | None = None, state_path: Path | None = None):
        super().__init__(cfg)
        self.name = self.cfg.get("title", "Bit Radar")
        self.radius_options = [max(5.0, min(float(r), 400.0)) for r in self.cfg.get("radius_options", [25, 50, 100, 200])]
        self.radius_km = max(5.0, min(float(self.cfg.get("radius_km", 50)), 400.0))
        # cidades: "" = a de casa (RADAR_LAT/LON ou a do clima); as outras como "Cidade/Estado"
        raw = config.RADAR_CITIES if cities is None else cities
        self.cities = [""] + [c.strip() for c in raw.split(";") if c.strip()]
        self.city = ""
        self.picking = False  # lista de cidades aberta
        self.path = state_path or config.DB_PATH.parent / "apps_state.json"
        self._geo_cache: dict[str, tuple[float, float, str]] = {}
        self.max_items = max(1, min(int(self.cfg.get("max_items", 6)), 16))
        self.interval = max(10, int(self.cfg.get("interval", 60)))
        self.low_alt_m = float(self.cfg.get("low_alt_m", 1500))
        self.near_km = float(self.cfg.get("near_km", 10))
        self._center = center
        self.visible = False  # o backend liga quando alguma placa abre o radar
        self.mode = "lista"  # lista | mapa
        self.detail: str | None = None  # hex do aviao aberto nos detalhes
        self.planes: list[dict] = []  # ordenados por distancia, ja com dist/brg/x/y
        self.fetched_at = 0.0
        self.next_at = 0.0
        self.error = ""
        self.quota: dict = {}
        self._load()

    # ------------------------------------------------------- preferencias

    def _load(self) -> None:
        try:
            st = json.loads(self.path.read_text(encoding="utf-8")).get(self.id, {})
        except (OSError, ValueError):
            return
        r = st.get("radius_km")
        if isinstance(r, (int, float)) and 5 <= r <= 400:
            self.radius_km = float(r)
        if st.get("city") in self.cities:
            self.city = st["city"]
        self._geo_cache = {k: tuple(v) for k, v in (st.get("geo") or {}).items() if k in self.cities}

    def _save(self) -> None:
        try:
            all_ = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            all_ = {}
        all_[self.id] = {"radius_km": self.radius_km, "city": self.city,
                         "geo": {k: list(v) for k, v in self._geo_cache.items()}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(all_, ensure_ascii=False), encoding="utf-8")

    def _changed(self) -> None:
        """Raio ou cidade mudou: descarta os avioes e consulta de novo na hora (salvo se a API mandou esperar)."""
        self.planes, self.fetched_at, self.detail = [], 0.0, None
        self._save()
        if self.error != "HTTP 429":
            self.next_at = 0.0
            if self.visible:
                self.fetch()

    @staticmethod
    def city_label(c: str) -> str:
        return c.split("/")[0].strip()

    # ------------------------------------------------------------ dados

    def center(self) -> tuple[float, float, str] | None:
        if self.city:
            return self._city_center(self.city)
        if self._center:
            return self._center
        if config.RADAR_LAT and config.RADAR_LON:
            self._center = (float(config.RADAR_LAT), float(config.RADAR_LON), config.WEATHER_CITY or "")
            return self._center
        from ..weather import Weather  # usa o mesmo geo.json do clima

        try:
            g = Weather(config.WEATHER_CITY, config.WEATHER_STATE)._geocode()
        except Exception as e:
            log.warning("radar sem localizacao: %s", e)
            return None
        if g:
            self._center = (float(g["lat"]), float(g["lon"]), g.get("name", ""))
        return self._center

    def _city_center(self, c: str) -> tuple[float, float, str] | None:
        if c in self._geo_cache:
            return self._geo_cache[c]
        from ..weather import geocode

        city, _, state = c.partition("/")
        try:
            g = geocode(city.strip(), state.strip())
        except Exception as e:
            log.warning("radar: nao achei %s: %s", c, e)
            return None
        if not g:
            return None
        self._geo_cache[c] = (float(g["lat"]), float(g["lon"]), g.get("name") or city.strip())
        self._save()
        return self._geo_cache[c]

    def home_label(self) -> str:
        """Nome da cidade de casa sem ir a rede (screen() precisa ser rapido)."""
        return (self._center[2] if self._center else "") or config.WEATHER_CITY or "Casa"

    def _gap(self, headers: dict) -> float:
        """Intervalo ate a proxima consulta: o configurado, esticado para nao estourar a cota do dia."""
        gap = float(self.interval)
        try:
            remaining = int(str(headers.get("x-ratelimit-remaining", "")).split(",")[0])
            reset = float(str(headers.get("x-ratelimit-reset", "")).split(",")[0])
            self.quota = {"restantes": remaining, "zera_em_s": reset}
            gap = max(gap, reset / max(remaining - 10, 1))  # guarda 10 de folga
        except ValueError:
            pass
        return min(gap, 3600.0)

    def fetch(self) -> None:
        c = self.center()
        if not c:
            self.error = (f"não achei {self.city_label(self.city)}" if self.city
                          else "sem localização (WEATHER_CITY ou RADAR_LAT/RADAR_LON)")
            self.next_at = time.time() + 600
            return
        lat0, lon0, _ = c
        nm = max(1, min(250, math.ceil(self.radius_km / KT)))
        try:
            data, headers = _fetch(API_URL.format(lat=lat0, lon=lon0, nm=nm))
        except urllib.error.HTTPError as e:
            wait = 300.0
            if e.code == 429:
                try:
                    wait = float(e.headers.get("Retry-After") or 900)
                except ValueError:
                    wait = 900.0
            self.error = f"HTTP {e.code}"
            self.next_at = time.time() + min(wait, 6 * 3600)
            return
        except Exception as e:  # rede fora, timeout, JSON ruim
            self.error = type(e).__name__
            self.next_at = time.time() + 120
            return
        self.error = ""
        self.fetched_at = time.time()
        self.next_at = self.fetched_at + self._gap(headers)
        self.planes = self.process(data.get("ac") or [], lat0, lon0)

    def process(self, ac: list[dict], lat0: float, lon0: float) -> list[dict]:
        out = []
        for a in ac:
            lat, lon = a.get("lat"), a.get("lon")
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            e, n = offset_km(lat0, lon0, lat, lon)
            dist = math.hypot(e, n)
            if dist > self.radius_km:
                continue
            p = dict(a)
            p["_dist"] = dist
            p["_brg"] = math.degrees(math.atan2(e, n)) % 360
            p["_x"] = round(e / self.radius_km * 1000)
            p["_y"] = round(-n / self.radius_km * 1000)  # y da tela cresce para baixo
            out.append(p)
        out.sort(key=lambda p: p["_dist"])
        return out

    def refresh(self) -> None:
        if self.visible and time.time() >= self.next_at:
            self.fetch()

    # ----------------------------------------------------------- toques

    def action(self, device_id: str, action: str, value: str) -> bool:
        if action == "detail":
            self.detail = value or None
        elif action == "back":
            self.detail, self.picking = None, False
        elif action in ("map", "list"):
            self.mode, self.detail = ("mapa" if action == "map" else "lista"), None
        elif action == "radius":  # proximo raio da lista (volta ao primeiro depois do ultimo)
            opts = self.radius_options
            self.radius_km = next((r for r in opts if r > self.radius_km), opts[0])
            self._changed()
        elif action == "cities":
            self.picking, self.detail = True, None
        elif action == "city":
            self.picking = False
            try:
                c = self.cities[int(value)]
            except (ValueError, IndexError):
                return True
            if c != self.city:
                self.city = c
                self._changed()
        else:
            return False
        return True

    # ------------------------------------------------------------ telas

    def _low_near(self, p: dict) -> bool:
        alt = p.get("alt_baro")
        return isinstance(alt, (int, float)) and alt * FT < self.low_alt_m and p["_dist"] < self.near_km

    def _state(self, p: dict) -> str:
        if p.get("alt_baro") == "ground":
            return "off"
        return "warn" if self._low_near(p) else "ok"

    def _title(self) -> str:
        hora = time.strftime("%H:%M", time.localtime(self.fetched_at)) if self.fetched_at else "--:--"
        return f"{self.name} · {hora}"

    def _radius_btn(self) -> dict:
        return {"id": "radius", "label": f"{round(self.radius_km)} km"}

    def _place(self) -> str:
        return self.city_label(self.city) if self.city else self.home_label()

    def _cities_screen(self) -> dict:
        items = []
        for i, c in enumerate(self.cities):
            name = self.city_label(c) if c else self.home_label()
            cur = c == self.city
            items.append({"label": name, "state": "ok" if cur else "off", "value": "atual" if cur else "",
                          "action": "city", "id": str(i)})
        return {"layout": "status", "title": "Escolha a cidade", "refresh": 60, "items": items,
                "buttons": [{"id": "back", "label": "Voltar"}]}

    def screen(self) -> dict:
        if self.picking:
            return self._cities_screen()
        if self.detail:
            return self._detail_screen()
        btns = [{"id": "map", "label": "Mapa"}, self._radius_btn(), {"id": "cities", "label": "Cidade"}]
        if not self.fetched_at:
            text = f"Sem dados: {self.error}" if self.error else f"Procurando aviões em {self._place()}…"
            return {"layout": "message", "title": self.name, "icon": "warn" if self.error else "info",
                    "text": text, "refresh": 15, "buttons": btns[1:]}
        alert = any(self._low_near(p) for p in self.planes)
        if self.mode == "mapa":
            return self._map_screen(alert)
        top = self.planes[: self.max_items]
        if not top:
            return {"layout": "message", "title": self._title(), "icon": "info", "refresh": 30,
                    "text": f"Nenhum avião a menos de {round(self.radius_km)} km de {self._place()}",
                    "buttons": btns}
        items = [{"label": plane_name(p), "state": self._state(p),  # fonte 20: so o voo cabe a esquerda
                  "value": f"{fmt_alt(p)} · {round(p['_dist'])} km {cardinal(p['_brg'])}",
                  "action": "detail", "id": p["hex"]}
                 for p in top]
        return {"layout": "status", "title": self._title(), "refresh": 30, "items": items, "alert": alert,
                "buttons": btns}

    def _rings(self) -> list[dict]:
        r = self.radius_km
        return [{"r": round(f * 1000), "label": f"{round(r * f)} km"} for f in (1 / 3, 2 / 3, 1)]

    def _map_screen(self, alert: bool) -> dict:
        planes = []
        for i, p in enumerate(self.planes[:16]):
            d = {"id": p["hex"], "x": p["_x"], "y": p["_y"], "state": self._state(p)}
            if isinstance(p.get("track"), (int, float)):
                d["hdg"] = round(p["track"])
            if i < 3:  # nome so nos 3 mais perto (tela pequena)
                d["label"] = plane_name(p)
            planes.append(d)
        lines = [f"{len(self.planes)} avi{'ão' if len(self.planes) == 1 else 'ões'}"]
        if self.planes:
            p = self.planes[0]
            lines += ["Mais perto:", plane_name(p), f"{round(p['_dist'])} km {cardinal(p['_brg'])}", fmt_alt(p)]
        return {"layout": "radar", "title": self._title(), "refresh": 30, "center": self._place(),
                "rings": self._rings(), "planes": planes, "lines": lines, "alert": alert,
                "buttons": [{"id": "list", "label": "Lista"}, self._radius_btn()]}

    def _detail_screen(self) -> dict:
        p = next((x for x in self.planes if x.get("hex") == self.detail), None)
        back = [{"id": "back", "label": "Voltar"}]
        if not p:
            return {"layout": "message", "title": self.name, "icon": "info", "refresh": 30,
                    "text": "O avião saiu do alcance", "buttons": back}
        alt = p.get("alt_baro")
        alt_v = fmt_alt(p) + (f" ({fmt_int(alt)} ft)" if isinstance(alt, (int, float)) else "")
        items = [{"label": "Altitude", "value": alt_v}]
        tipo = " ".join(x for x in (p.get("t") or "", p.get("desc") or "") if x)
        if tipo:
            items.append({"label": "Modelo", "value": tipo})
        items.append({"label": "Distância", "value": f"{p['_dist']:.1f} km {cardinal(p['_brg'])}".replace(".", ",")})
        if isinstance(p.get("gs"), (int, float)):
            items.append({"label": "Velocidade", "value": f"{round(p['gs'] * KT)} km/h"})
        if isinstance(p.get("track"), (int, float)):
            items.append({"label": "Rumo", "value": f"{round(p['track'])}° {cardinal(p['track'])}"})
        rate = p.get("baro_rate")
        if isinstance(rate, (int, float)) and abs(rate) >= 200:
            items.append({"label": "Subida" if rate > 0 else "Descida", "value": f"{abs(rate) * FT / 60:.1f} m/s".replace(".", ",")})
        if p.get("r"):
            items.append({"label": "Matrícula", "value": p["r"]})
        if p.get("ownOp"):
            items.append({"label": "Operador", "value": str(p["ownOp"])[:24]})
        for it in items:
            it["state"] = self._state(p)
        return {"layout": "status", "title": plane_name(p), "refresh": 30, "items": items, "buttons": back}

    def summary(self) -> dict:
        return {"visivel": self.visible, "modo": self.mode, "raio_km": self.radius_km,
                "cidade": self.city or "(casa)", "avioes": len(self.planes), "ultima": self.fetched_at,
                "proxima": self.next_at, "erro": self.error, "cota": self.quota}
