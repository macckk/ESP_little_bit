import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from app.apps import CATALOG
from app.apps.radar import RadarApp, cardinal, fmt_alt

CENTRO = (-23.55, -46.63, "Cidade")  # coordenadas genericas (nao e a cidade do usuario)


def aviao(hex_, dlat, dlon, alt, **kw):
    a = {"hex": hex_, "lat": CENTRO[0] + dlat, "lon": CENTRO[1] + dlon, "alt_baro": alt}
    a.update(kw)
    return a


RESPOSTA = {"ac": [
    aviao("a1", 0.30, 0.0, 36000, flight="TAM3878 ", t="A320", gs=450, track=180, r="PR-XYZ"),  # ~33 km N
    aviao("a2", 0.0, 0.05, 3000, flight="GLO1234", track=90, baro_rate=-1200),  # ~5 km L, baixo e perto
    aviao("a3", -0.10, -0.10, "ground", r="PP-ABC"),  # ~15 km SO, no solo
    aviao("a4", 2.0, 0.0, 30000, flight="LONGE1"),  # ~220 km: fora do raio
    {"hex": "a5", "alt_baro": 10000},  # sem posicao
]}
HEADERS = {"x-ratelimit-remaining": "400, 400;w=86400", "x-ratelimit-reset": "36000"}


_TMP = tempfile.TemporaryDirectory()


def radar(cities="", state=None, **cfg):
    """Radar de teste: estado num arquivo temporario (nunca o data/ de verdade)."""
    path = state or Path(tempfile.mkdtemp(dir=_TMP.name)) / "st.json"
    r = RadarApp({"radius_km": 50, **cfg}, center=CENTRO, cities=cities, state_path=path)
    r.visible = True
    return r


class FuncoesTest(unittest.TestCase):
    def test_cardinal_e_altitude(self):
        self.assertEqual([cardinal(d) for d in (0, 44, 90, 135, 180, 230, 270, 316, 359)],
                         ["N", "NE", "L", "SE", "S", "SO", "O", "NO", "N"])
        self.assertEqual(fmt_alt({"alt_baro": 36000}), "10.970 m")
        self.assertEqual(fmt_alt({"alt_baro": "ground"}), "no solo")
        self.assertEqual(fmt_alt({}), "?")


class RadarTest(unittest.TestCase):
    def carregar(self, r):
        with mock.patch("app.apps.radar._fetch", return_value=(RESPOSTA, HEADERS)) as f:
            r.refresh()
        return f

    def test_registrado(self):
        self.assertIs(CATALOG["radar"], RadarApp)

    def test_lista_ordenada_e_filtrada(self):
        r = radar()
        self.assertEqual(r.screen()["layout"], "message")  # antes da 1a consulta
        f = self.carregar(r)
        url = f.call_args[0][0]
        self.assertIn("/v2/point/-23.55/-46.63/27", url)  # 50 km = 27 nm, coordenadas com 2 casas
        s = r.screen()
        self.assertEqual(s["layout"], "status")
        self.assertEqual([i["id"] for i in s["items"]], ["a2", "a3", "a1"])  # mais perto primeiro
        self.assertEqual(s["items"][0]["label"], "GLO1234")
        self.assertEqual(s["items"][0]["value"], "910 m · 5 km L")
        self.assertEqual([i["state"] for i in s["items"]], ["warn", "off", "ok"])
        self.assertTrue(all(i["action"] == "detail" for i in s["items"]))
        self.assertEqual((s["items"][1]["label"], s["items"][1]["value"]), ("PP-ABC", "no solo · 15 km SO"))  # sem voo: matricula
        self.assertTrue(s["alert"])  # a2 baixo e perto
        self.assertEqual(s["buttons"][0], {"id": "map", "label": "Mapa"})

    def test_max_itens(self):
        r = radar(max_items=2)
        self.carregar(r)
        self.assertEqual(len(r.screen()["items"]), 2)

    def test_detalhes_e_voltar(self):
        r = radar()
        self.carregar(r)
        self.assertTrue(r.action("d", "detail", "a1"))
        s = r.screen()
        self.assertEqual(s["title"], "TAM3878")
        vals = {i["label"]: i["value"] for i in s["items"]}
        self.assertEqual(vals["Altitude"], "10.970 m (36.000 ft)")
        self.assertEqual(vals["Velocidade"], "833 km/h")
        self.assertEqual(vals["Rumo"], "180° S")
        self.assertEqual(vals["Matrícula"], "PR-XYZ")
        self.assertEqual(s["buttons"][0]["id"], "back")
        r.action("d", "detail", "sumiu")
        self.assertEqual(r.screen()["layout"], "message")
        self.assertTrue(r.action("d", "back", ""))
        self.assertEqual(r.screen()["layout"], "status")
        self.assertFalse(r.action("d", "outra", ""))

    def test_descida(self):
        r = radar()
        self.carregar(r)
        r.action("d", "detail", "a2")
        vals = {i["label"]: i["value"] for i in r.screen()["items"]}
        self.assertEqual(vals["Descida"], "6,1 m/s")

    def test_mapa(self):
        r = radar()
        self.carregar(r)
        self.assertTrue(r.action("d", "map", ""))
        s = r.screen()
        self.assertEqual(s["layout"], "radar")
        self.assertEqual(s["center"], "Cidade")
        self.assertEqual([g["label"] for g in s["rings"]], ["17 km", "33 km", "50 km"])
        self.assertEqual(s["rings"][-1]["r"], 1000)
        p = {x["id"]: x for x in s["planes"]}
        self.assertEqual(set(p), {"a1", "a2", "a3"})
        self.assertTrue(p["a1"]["y"] < -600 and abs(p["a1"]["x"]) < 5)  # norte = para cima
        self.assertTrue(p["a2"]["x"] > 90 and abs(p["a2"]["y"]) < 5)  # leste = direita
        self.assertTrue(p["a3"]["x"] < 0 and p["a3"]["y"] > 0)  # sudoeste
        self.assertEqual(p["a1"]["hdg"], 180)
        self.assertNotIn("hdg", p["a3"])
        self.assertTrue(all(-1000 <= v["x"] <= 1000 and -1000 <= v["y"] <= 1000 for v in s["planes"]))
        self.assertEqual(s["lines"][0], "3 aviões")
        self.assertEqual(s["buttons"][0]["id"], "list")
        r.action("d", "list", "")
        self.assertEqual(r.screen()["layout"], "status")


class CotaTest(unittest.TestCase):
    def test_so_consulta_quando_visivel_e_no_intervalo(self):
        r = radar(interval=60)
        r.visible = False
        with mock.patch("app.apps.radar._fetch", return_value=(RESPOSTA, HEADERS)) as f:
            r.refresh()
            self.assertEqual(f.call_count, 0)
            r.visible = True
            r.refresh()
            r.refresh()  # cache: nao consulta de novo antes do intervalo
            self.assertEqual(f.call_count, 1)
        # 400 restantes em 10 h -> uma a cada ~92 s (mais que os 60 s configurados)
        self.assertAlmostEqual(r.next_at - r.fetched_at, 36000 / 390, places=1)
        self.assertEqual(r.quota, {"restantes": 400, "zera_em_s": 36000.0})

    def test_429_respeita_retry_after(self):
        r = radar()
        err = urllib.error.HTTPError("u", 429, "Too Many", {"Retry-After": "1800"}, None)
        with mock.patch("app.apps.radar._fetch", side_effect=err):
            r.refresh()
        self.assertEqual(r.error, "HTTP 429")
        self.assertGreater(r.next_at, time.time() + 1700)
        s = r.screen()
        self.assertEqual(s["layout"], "message")
        self.assertIn("HTTP 429", s["text"])

    def test_rede_fora_mantem_ultimos_dados(self):
        r = radar()
        with mock.patch("app.apps.radar._fetch", return_value=(RESPOSTA, HEADERS)):
            r.refresh()
        r.next_at = 0
        with mock.patch("app.apps.radar._fetch", side_effect=OSError("sem rede")):
            r.refresh()
        self.assertEqual(r.error, "OSError")
        self.assertEqual(len(r.screen()["items"]), 3)


GEO = {"Campinas": {"name": "Campinas", "lat": -22.91, "lon": -47.06}}


class EscolhaTest(unittest.TestCase):
    def test_botoes(self):
        r = radar()
        with mock.patch("app.apps.radar._fetch", return_value=(RESPOSTA, HEADERS)):
            r.refresh()
        self.assertEqual([b["id"] for b in r.screen()["buttons"]], ["map", "radius", "cities"])
        self.assertEqual(r.screen()["buttons"][1]["label"], "50 km")
        r.action("d", "map", "")
        self.assertEqual([b["label"] for b in r.screen()["buttons"]], ["Lista", "50 km"])

    def test_raio_gira_salva_e_consulta_de_novo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "st.json"
            r = radar(state=path)
            with mock.patch("app.apps.radar._fetch", return_value=(RESPOSTA, HEADERS)) as f:
                r.refresh()
                for esperado in (100, 200, 25, 50, 100):
                    self.assertTrue(r.action("d", "radius", ""))
                    self.assertEqual(r.radius_km, esperado)
                self.assertEqual(f.call_count, 6)  # cada troca busca na hora
                self.assertIn("/54", f.call_args[0][0])  # 100 km = 54 nm
            self.assertEqual(radar(state=path).radius_km, 100)  # lembra depois de reiniciar

    def test_troca_de_raio_nao_fura_429(self):
        r = radar()
        r.error, r.next_at = "HTTP 429", time.time() + 900
        with mock.patch("app.apps.radar._fetch") as f:
            r.action("d", "radius", "")
        self.assertEqual(f.call_count, 0)
        self.assertGreater(r.next_at, time.time())

    def test_escolher_cidade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "st.json"
            r = radar(cities="Campinas/São Paulo; Inexistente/XX", state=path)
            self.assertTrue(r.action("d", "cities", ""))
            s = r.screen()
            self.assertEqual(s["title"], "Escolha a cidade")
            self.assertEqual([(i["label"], i["value"]) for i in s["items"]],
                             [("Cidade", "atual"), ("Campinas", ""), ("Inexistente", "")])
            self.assertEqual(s["items"][1]["action"], "city")
            geo = mock.patch("app.weather.geocode", side_effect=lambda c, st: GEO.get(c))
            with geo as g, mock.patch("app.apps.radar._fetch", return_value=({"ac": []}, HEADERS)) as f:
                self.assertTrue(r.action("d", "city", "1"))
                self.assertEqual(g.call_args[0], ("Campinas", "São Paulo"))
                self.assertIn("/v2/point/-22.91/-47.06/", f.call_args[0][0])
            self.assertFalse(r.picking)
            s = r.screen()
            self.assertIn("de Campinas", s["text"])  # nenhum aviao perto da cidade nova
            r.action("d", "map", "")
            self.assertEqual(r.screen()["center"], "Campinas")
            # reinicio: lembra a cidade e as coordenadas (sem geocodificar de novo)
            r2 = radar(cities="Campinas/São Paulo", state=path)
            with mock.patch("app.weather.geocode") as g2:
                self.assertEqual(r2.center()[:2], (-22.91, -47.06))
            self.assertEqual(g2.call_count, 0)
            # cidade que o geocoding nao acha: mensagem de erro, sem quebrar
            with mock.patch("app.weather.geocode", return_value=None):
                r.action("d", "city", "2")
            self.assertIn("não achei Inexistente", r.screen()["text"])
            r.action("d", "city", "0")  # volta para casa
            self.assertEqual(r.center(), CENTRO)

    def test_cidade_fora_da_lista_e_ignorada(self):
        r = radar(cities="Campinas/SP")
        self.assertTrue(r.action("d", "city", "9"))
        self.assertEqual(r.city, "")


if __name__ == "__main__":
    unittest.main()
