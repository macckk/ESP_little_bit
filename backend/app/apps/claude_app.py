"""App "Claude": os projetos do Claude Code em cartoes (cada um com o Claude em pixel art) e o uso do plano.

Tres abas, trocadas pelos botoes de baixo:
  Projetos: um cartao por pasta de projeto, com o estado ao vivo (hooks), ha quanto tempo foi usado,
            quantas sessoes teve e uma barra com a parte dos tokens do periodo;
  Uso:      limites do plano (5 h e semana, quando a linha de status do Claude Code de terminal manda),
            ritmo da semana e tokens/prompts medidos no PC;
  Ajustes:  periodo, cores dos cartoes e ordem.

Os dados vem do app "pet" (hooks, historico, transcripts e linha de status); este app so monta as telas.
O nome do projeto aparece na placa (rede local); nada sai do PC.
"""
from __future__ import annotations

import json
import time
import zlib
from datetime import datetime
from pathlib import Path

from .. import config
from ..plan import fmt_reset
from ..usage import fmt_duration
from .base import App

TABS = [("projetos", "Projetos"), ("uso", "Uso"), ("ajustes", "Ajustes")]
DAYS_OPTIONS = [1, 7, 30]
MAX_CARDS = 12
# deslocamento de matiz (graus) sobre o laranja do Claude: uma cor por projeto
HUES = [0, 150, 200, 265, 320, 95, 45, 230, 175, 290]
LIVE_PRIORITY = {"attention": 3, "working": 2, "done": 1, "idle": 0}


def fmt_ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return "agora"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1e6:.1f} mi".replace(".", ",")
    if n >= 1000:
        return f"{n / 1000:.0f} mil"
    return str(n)


def fmt_left(seconds: float) -> str:
    """3h17m, 3d1h, 12 min"""
    s = max(0, int(seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m} min"


def pct_color(p: float) -> str:
    return "#E53935" if p >= 90 else "#FFB300" if p >= 70 else "#26C6DA"


class ClaudeApp(App):
    id = "claude"
    name = "Claude"

    def __init__(self, cfg: dict | None = None, state_path: Path | None = None):
        super().__init__(cfg)
        self.name = self.cfg.get("title", "Claude")
        self.src = None  # PetApp (ligado em main.py): hooks, historico, uso e plano
        self.tab = "projetos"
        self.days = 7
        self.colors = True  # uma cor por projeto (False = todos laranja)
        self.order = "recentes"
        self.path = state_path or config.DB_PATH.parent / "apps_state.json"
        self._projects: list[dict] = []
        self._tokens: dict[str, int] = {}
        self._session_project: dict[str, str] = {}  # sessao -> projeto onde ela comecou
        self._win: dict[str, tuple[int, int, int]] = {}  # "5h"/"7d"/"hoje" -> (prompts, respostas, tokens)
        self._active_today = 0
        self._load()

    def attach(self, pet_app) -> None:
        self.src = pet_app

    # ------------------------------------------------------- preferencias

    def _load(self) -> None:
        try:
            st = json.loads(self.path.read_text(encoding="utf-8")).get(self.id, {})
        except (OSError, ValueError):
            return
        if st.get("days") in DAYS_OPTIONS:
            self.days = st["days"]
        if isinstance(st.get("colors"), bool):
            self.colors = st["colors"]
        if st.get("order") in ("recentes", "nome"):
            self.order = st["order"]

    def _save(self) -> None:
        try:
            all_ = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            all_ = {}
        all_[self.id] = {"days": self.days, "colors": self.colors, "order": self.order}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(all_, ensure_ascii=False), encoding="utf-8")

    # ------------------------------------------------------------- dados

    def refresh(self) -> None:
        if not self.src:
            return
        now = time.time()
        since = now - self.days * 86400
        sessions = self.src.store.session_projects(since)
        self._session_project = {sid: v[0] for sid, v in sessions.items()}
        self._projects = self.src.store.projects(since)
        self._tokens = {}
        for sid, tok in self.src.usage.tokens_by_session(since).items():
            proj = self._session_project.get(sid)
            if proj:
                self._tokens[proj] = self._tokens.get(proj, 0) + tok
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        for key, since in (("5h", now - 5 * 3600), ("7d", now - 7 * 86400), ("hoje", midnight)):
            resp, tok = self.src.usage.window(since)
            self._win[key] = (self.src.store.count_since("UserPromptSubmit", since), resp, tok)
        self._active_today = self.src.usage.active_seconds_today(now)

    def _live(self) -> dict[str, str]:
        """projeto -> estado mais urgente das sessoes abertas agora."""
        out: dict[str, str] = {}
        if not self.src:
            return out
        self.src.pet.expire()
        for s in self.src.pet.sessions.values():
            s_proj = self._session_project.get(s.id, s.project)
            if s_proj and LIVE_PRIORITY[s.state] >= LIVE_PRIORITY.get(out.get(s_proj, "idle"), 0):
                out[s_proj] = s.state
        return out

    # ------------------------------------------------------------- telas

    def _tabs(self) -> list[dict]:
        return [{"id": f"tab_{t}", "label": label, "active": t == self.tab} for t, label in TABS]

    def _hue(self, project: str) -> int:
        return HUES[zlib.crc32(project.encode()) % len(HUES)] if self.colors else 0

    def _cards(self, live: dict[str, str], now: float) -> list[dict]:
        projs = {p["project"]: dict(p) for p in self._projects}
        for name in live:  # sessao nova que o historico em cache ainda nao tem
            projs.setdefault(name, {"project": name, "last": now, "sessions": 1, "prompts": 0})
        items = list(projs.values())
        if self.order == "nome":
            items.sort(key=lambda p: p["project"].lower())
        else:  # quem precisa de voce primeiro, depois quem trabalha, depois o mais recente
            items.sort(key=lambda p: (LIVE_PRIORITY.get(live.get(p["project"], ""), -1), p["last"]), reverse=True)
        top_tok = max(self._tokens.values(), default=0)
        cards = []
        for p in items[:MAX_CARDS]:
            name = p["project"]
            st = live.get(name)
            if st == "attention":
                s, sub = "attn", "Precisa de você"
            elif st == "working":
                s, sub = "work", "Trabalhando"
            elif st == "done":
                s, sub = "done", "Terminou"
            else:
                s, sub = ("idle" if st == "idle" else "sleep"), "Livre · " + fmt_ago(now - p["last"])
            tok = self._tokens.get(name, 0)
            cards.append({"name": name, "sub": sub, "n": str(p["sessions"]), "s": s, "hue": self._hue(name),
                          "bar": round(100 * tok / top_tok) if top_tok else 0})
        return cards

    def _title(self, live: dict[str, str], total: int) -> str:
        busy = sum(1 for v in live.values() if v in ("working", "attention"))
        return f"{self.name} · {busy}/{total} ativos"

    def _screen_projects(self, now: float) -> dict:
        live = self._live()
        cards = self._cards(live, now)
        if not cards:
            return {"layout": "message", "icon": "info", "title": self.name,
                    "text": f"Nenhum projeto nos últimos {self.days} dia(s)."}
        total = len({p["project"] for p in self._projects} | set(live))
        return {"layout": "agents", "title": self._title(live, total), "sprite": "claude", "cards": cards}

    def _screen_usage(self, now: float) -> dict:
        bars, lines = [], []
        plan = self.src.plan if self.src else None
        if plan and plan.has_data(now):
            for key, label, period in (("five_hour", "5H", 5 * 3600), ("seven_day", "7D", 7 * 86400)):
                w = plan.window(key, now)
                if not w:
                    continue
                pct = w["used_percentage"]
                r = w.get("resets_at")
                left = f"renova em {fmt_left(r - now)}" if isinstance(r, (int, float)) else ""
                bars.append({"label": label, "pct": round(pct), "left": left,
                             "right": fmt_reset(r, now), "color": pct_color(pct)})
                if key == "seven_day" and isinstance(r, (int, float)):
                    elapsed = period - (r - now)
                    if elapsed > 6 * 3600 and pct > 0:
                        proj = min(999, pct * period / elapsed)
                        lines.append({"text": f"Ritmo: ~{proj:.0f}% no fim da semana",
                                      "color": "#FFB300" if proj >= 90 else "#81C784"})
        for key, label in (("5h", "5h"), ("hoje", "Hoje"), ("7d", "7d")):
            prompts, _resp, tok = self._win.get(key, (0, 0, 0))
            lines.append({"text": f"{label}: {prompts} prompt{'s' if prompts != 1 else ''} · {fmt_tokens(tok)} tok"})
        if bars:
            lines.append({"text": f"Limites lidos há {fmt_ago(now - plan.received_at)}", "color": "#64B5F6"})
        else:
            lines.append({"text": f"Ativo hoje: {fmt_duration(self._active_today)}"})
            lines.append({"text": "Limites %: só com o claude no terminal", "color": "#9E9E9E"})
        return {"layout": "bars", "title": self.name + " · Uso", "bars": bars, "lines": lines}

    def _screen_settings(self) -> dict:
        return {"layout": "status", "title": self.name + " · Ajustes", "items": [
            {"label": "Período", "value": f"{self.days} dia{'s' if self.days > 1 else ''}",
             "state": "ok", "action": "set", "id": "days"},
            {"label": "Cores", "value": "uma por projeto" if self.colors else "laranja",
             "state": "ok", "action": "set", "id": "colors"},
            {"label": "Ordem", "value": "mais recentes" if self.order == "recentes" else "por nome",
             "state": "ok", "action": "set", "id": "order"},
        ]}

    def screen(self) -> dict:
        now = time.time()
        if self.tab == "uso":
            sc = self._screen_usage(now)
        elif self.tab == "ajustes":
            sc = self._screen_settings()
        else:
            sc = self._screen_projects(now)
        sc["tabs"] = True
        sc["buttons"] = self._tabs()
        sc["refresh"] = 30
        if self.src:
            sc["sprites"] = self.src.sprites.listing()  # garante o "claude" na placa mesmo sem abrir o pet
        return sc

    def action(self, device_id: str, action: str, value: str) -> bool:
        if action.startswith("tab_") and action[4:] in dict(TABS):
            self.tab = action[4:]
            return True
        if action == "set":
            if value == "days":
                self.days = DAYS_OPTIONS[(DAYS_OPTIONS.index(self.days) + 1) % len(DAYS_OPTIONS)]
                self.refresh()
            elif value == "colors":
                self.colors = not self.colors
            elif value == "order":
                self.order = "nome" if self.order == "recentes" else "recentes"
            else:
                return False
            self._save()
            return True
        return False

    def summary(self) -> dict:
        return {"tab": self.tab, "days": self.days, "projects": len(self._projects), "windows": self._win}
