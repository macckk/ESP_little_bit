import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.apps.claude_app import ClaudeApp, fmt_ago, fmt_left, fmt_tokens
from app.pet import PetState
from app.plan import PlanState
from app.store import Store


class FakeUsage:
    def __init__(self, by_session):
        self.by_session = by_session

    def tokens_by_session(self, since):
        return dict(self.by_session)

    def window(self, since):
        return 3, 1_500_000

    def active_seconds_today(self, now=None):
        return 600


def ev(name, sid, cwd, **kw):
    return {"hook_event_name": name, "session_id": sid, "cwd": cwd, **kw}


class ClaudeAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.store = Store(tmp / "ev.db")
        self.pet = PetState()
        self.src = SimpleNamespace(store=self.store, pet=self.pet, plan=PlanState(),
                                   usage=FakeUsage({"s1": 900, "s2": 100}),
                                   sprites=SimpleNamespace(listing=lambda: [{"n": "claude", "v": "1"}]))
        self.app = ClaudeApp({}, state_path=tmp / "st.json")
        self.app.attach(self.src)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def send(self, e):
        self.pet.handle(e)
        s = self.pet.sessions.get(e["session_id"])
        self.store.add(e, s.project if s else "", "")

    def test_projetos_estado_e_cd_no_meio_da_sessao(self):
        self.send(ev("SessionStart", "s1", "C:/proj/Alfa"))
        self.send(ev("UserPromptSubmit", "s1", "C:/proj/Alfa"))
        self.send(ev("PreToolUse", "s1", "C:/proj/Alfa/sub", tool_name="Bash"))  # cd dentro da sessao
        self.send(ev("SessionStart", "s2", "C:/proj/Beta"))
        self.send(ev("Notification", "s2", "C:/proj/Beta", message="needs your permission"))
        self.app.refresh()
        s = self.app.screen()
        self.assertEqual(s["layout"], "agents")
        self.assertEqual(s["sprites"], [{"n": "claude", "v": "1"}])
        names = [c["name"] for c in s["cards"]]
        self.assertEqual(names, ["Beta", "Alfa"])  # quem precisa de voce primeiro; "sub" nao vira projeto
        beta, alfa = s["cards"]
        self.assertEqual((beta["s"], beta["sub"]), ("attn", "Precisa de você"))
        self.assertEqual((alfa["s"], alfa["sub"]), ("work", "Trabalhando"))
        self.assertEqual((alfa["bar"], beta["bar"]), (100, 11))  # parte dos tokens
        self.assertEqual(s["title"], "Claude · 2/2 ativos")
        self.assertTrue(s["tabs"])
        self.assertEqual([b["active"] for b in s["buttons"]], [True, False, False])

    def test_abas_ajustes_e_persistencia(self):
        self.assertEqual(self.app.screen()["layout"], "message")  # sem projetos ainda
        self.assertTrue(self.app.action("d", "tab_uso", ""))
        self.app.refresh()  # numeros medidos no PC: calculados no trabalho lento, nao na tela
        u = self.app.screen()
        self.assertEqual(u["layout"], "bars")
        self.assertEqual(u["bars"], [])  # sem linha de status: so as linhas medidas no PC
        self.assertIn("1,5 mi tok", u["lines"][0]["text"])
        self.assertTrue(self.app.action("d", "tab_ajustes", ""))
        self.assertTrue(self.app.action("d", "set", "days"))
        self.assertTrue(self.app.action("d", "set", "colors"))
        self.assertFalse(self.app.action("d", "set", "outra"))
        self.assertFalse(self.app.action("d", "tab_nada", ""))
        again = ClaudeApp({}, state_path=self.app.path)
        self.assertEqual((again.days, again.colors), (30, False))

    def test_barras_com_limites_do_plano(self):
        now = time.time()
        self.src.plan.update({"five_hour": {"used_percentage": 23, "resets_at": now + 3 * 3600},
                              "seven_day": {"used_percentage": 49, "resets_at": now + 3.5 * 86400}}, now)
        self.app.tab = "uso"
        s = self.app.screen()
        self.assertEqual([b["label"] for b in s["bars"]], ["5H", "7D"])
        self.assertEqual(s["bars"][0]["pct"], 23)
        self.assertTrue(s["bars"][0]["left"].startswith("renova em 2h5") or s["bars"][0]["left"].startswith("renova em 3h"))
        self.assertEqual(s["lines"][0]["text"], "Ritmo: ~98% no fim da semana")  # 49% na metade da semana

    def test_formatos(self):
        self.assertEqual((fmt_ago(30), fmt_ago(300), fmt_ago(7200), fmt_ago(3 * 86400)), ("agora", "5 min", "2h", "3d"))
        self.assertEqual((fmt_tokens(950), fmt_tokens(26_000), fmt_tokens(3_900_000)), ("950", "26 mil", "3,9 mi"))
        self.assertEqual((fmt_left(600), fmt_left(3 * 3600 + 17 * 60), fmt_left(3 * 86400 + 3600)),
                         ("10 min", "3h17m", "3d1h"))


if __name__ == "__main__":
    unittest.main()
