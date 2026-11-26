"""Anki glue: hooks, display-only rendering, prefetching.

How a rewrite reaches the screen without touching the note: Anki calls
``card_did_render`` after it has rendered a card. For the card the reviewer
is showing, we copy the note in memory, swap in the rewritten field text and
ask Anki to render that copy with the card's own template. Anki's cloze
filter therefore produces both sides from the same rewritten sentence. The
copy is never saved.
"""

from __future__ import annotations

import copy
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from anki import hooks as anki_hooks
from anki.consts import MODEL_CLOZE
from anki.template import TemplateRenderContext
from aqt import gui_hooks, mw
from aqt.qt import QAction

from . import cloze
from .cache import Cache, choose, needs_more
from .engine import Engine, Result
from .openrouter import BASE_URL, DEFAULT_MODEL, OpenRouterClient
from .secrets import SecretStore

ADDON_DIR = os.path.dirname(os.path.abspath(__file__))
USER_FILES = os.path.join(ADDON_DIR, "user_files")
TOGGLE_MESSAGE = "cloze_rephraser:toggle"
MAX_PINS = 200

LINK_HTML = (
    '<div class="cloze-rephraser-link" style="margin-top:1.4em;font-size:11px;'
    'opacity:.45;text-align:center;font-weight:normal;font-style:normal">'
    '<a href="#" style="color:inherit" onclick="pycmd(\'' + TOGGLE_MESSAGE + "');return false;\">"
    "{label}</a></div>"
)

# Run in the reviewer's bottom bar: puts a button after Anki's "Edit" (bottom
# left) and keeps its label in step with what the card shows.
BUTTON_JS = """
(function (state) {
  var btn = document.getElementById("cloze-rephraser-btn");
  if (!btn) {
    var cell = document.querySelector("#innertable td.stat");
    if (!cell) return;
    btn = document.createElement("button");
    btn.id = "cloze-rephraser-btn";
    btn.type = "button";
    btn.style.marginLeft = "4px";
    btn.style.whiteSpace = "nowrap";
    btn.addEventListener("click", function () { pycmd("%s"); });
    cell.appendChild(btn);
  }
  btn.style.display = state.visible ? "" : "none";
  btn.textContent = state.label;
  btn.title = state.title;
})(%s);
"""

# name -> (type, min, max); defaults come from config.json
_NUMERIC = {
    "max_alternates": (int, 1, 50),
    "prefetch_cards": (int, 0, 30),
    "temperature": (float, 0.0, 1.5),
    "timeout_seconds": (float, 3.0, 120.0),
    "max_attempts": (int, 1, 4),
    "min_words": (int, 1, 50),
    "max_chars": (int, 100, 20000),
}


def load_defaults() -> dict[str, Any]:
    with open(os.path.join(ADDON_DIR, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def clean_config(user: Any, defaults: dict[str, Any]) -> dict[str, Any]:
    """User config over defaults; anything of the wrong type or range is dropped."""
    out = dict(defaults)
    if not isinstance(user, dict):
        return out
    for key, default in defaults.items():
        if key not in user:
            continue
        value = user[key]
        if isinstance(default, bool):
            if isinstance(value, bool):
                out[key] = value
        elif key in _NUMERIC:
            kind, lo, hi = _NUMERIC[key]
            if isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi:
                out[key] = kind(value)
        elif isinstance(default, str) and isinstance(value, str):
            out[key] = value.strip()
    if not out["model"]:
        out["model"] = defaults.get("model") or DEFAULT_MODEL
    if not out["api_base"]:
        out["api_base"] = BASE_URL
    return out


@dataclass
class Pin:
    """What one showing of a card displays, fixed until the card is answered."""

    note_mod: int
    # field ord -> (source hash of the base text, alternate shown, never shown before)
    fields: dict[int, tuple[str, str, bool]] = field(default_factory=dict)
    first_review: bool = False  # never reviewed before: show the base card


class Rephraser:
    def __init__(self, module: str) -> None:
        self.module = module
        self.defaults = load_defaults()
        self.config = clean_config(mw.addonManager.getConfig(module), self.defaults)
        os.makedirs(USER_FILES, exist_ok=True)
        self.secrets = SecretStore(USER_FILES)
        self.cache: Cache | None = None
        self.engine: Engine | None = None
        self.pins: dict[int, Pin] = {}
        self.showing_original: set[int] = set()
        self._rendering = False
        self._ineligible: set[tuple[int, int, str]] = set()
        # For the settings dialog and tests: what the last render did.
        self.last_render: dict[str, Any] = {}
        self.errors = 0
        self.pruned = 0  # alternates deleted by the launch check

    # -- lifecycle -----------------------------------------------------------------
    def open(self) -> None:
        if self.cache is None:
            try:
                self.cache = Cache(os.path.join(USER_FILES, "cache.sqlite3"), owner=mw.pm.name or "")
            except Exception:
                self.cache = None
        self.pruned = self.prune_deleted_notes()
        if self.engine is None:
            self.engine = Engine(lambda fn: mw.taskman.run_on_main(fn))

    def prune_deleted_notes(self) -> int:
        """Launch check: drop the alternates of notes that no longer exist."""
        if self.cache is None or mw.col is None:
            return 0

        def existing(nids: list[int]) -> list[int]:
            found: list[int] = []
            for i in range(0, len(nids), 500):
                chunk = ",".join(str(int(n)) for n in nids[i : i + 500])
                found += mw.col.db.list(f"select id from notes where id in ({chunk})")
            return found

        try:
            return self.cache.prune(existing)
        except Exception:
            self.errors += 1
            return 0

    def close(self) -> None:
        if self.engine is not None:
            self.engine.shutdown()
            self.engine = None
        if self.cache is not None:
            self.cache.close()
            self.cache = None
        self.pins.clear()
        self.showing_original.clear()
        self._ineligible.clear()

    def save_config(self, config: dict[str, Any]) -> None:
        self.config = clean_config(config, self.defaults)
        mw.addonManager.writeConfig(self.module, self.config)
        if self.engine is not None:
            self.engine.reset()
        self._ineligible.clear()
        self._refresh_shortcuts()
        self.redraw()
        self.prefetch()

    @property
    def enabled(self) -> bool:
        return bool(self.config["enabled"])

    # -- which cards / fields ---------------------------------------------------------
    @staticmethod
    def _is_cloze_card(card: Any, note: Any) -> bool:
        try:
            if note.note_type()["type"] == MODEL_CLOZE:
                return True
            return "cloze:" in card.template()["qfmt"]
        except Exception:
            return False

    def _cloze_fields(self, note: Any) -> list[tuple[int, str, str]]:
        """(field ord, text, source hash) for every field with cloze markup."""
        return [
            (i, text, cloze.source_hash(text))
            for i, text in enumerate(note.fields)
            if cloze.has_cloze(text)
        ]

    # -- rendering ----------------------------------------------------------------------
    def on_card_did_render(self, output: Any, ctx: Any) -> None:
        if self._rendering or not self.enabled or self.cache is None:
            return
        try:
            card = ctx.card()
            reviewer = mw.reviewer
            if reviewer is None or reviewer.card is not card or mw.state != "review":
                return
            self.last_render = {"card": card.id, "shown": "original"}
            note = ctx.note()
            if not self._is_cloze_card(card, note):
                return
            pin = self._pin_for(card, note)
            rewritten = {i: text for i, (_h, text, _f) in pin.fields.items()}
            if not rewritten:
                if pin.first_review:
                    self.last_render["shown"] = "original (first review)"
                return
            link = bool(self.config["show_original_link"])
            if card.id in self.showing_original:
                if link:
                    self._append_link(output, "show rephrased")
                self.last_render = {"card": card.id, "shown": "original (toggled)"}
                return
            new = self._render(card, note, rewritten)
            output.question_text = new.question_text
            output.answer_text = new.answer_text
            output.question_av_tags = new.question_av_tags
            output.answer_av_tags = new.answer_av_tags
            if link:
                self._append_link(output, "show original")
            new_wording = any(f for (_h, _t, f) in pin.fields.values())
            self.last_render = {"card": card.id, "shown": "new" if new_wording else "repeat"}
        except Exception:
            # Whatever went wrong, Anki's own render in ``output`` is intact.
            self.errors += 1
            self.last_render = {"shown": "original (error)"}

    @staticmethod
    def _append_link(output: Any, label: str) -> None:
        html = LINK_HTML.format(label=label)
        output.question_text += html
        output.answer_text += html

    def _pin_for(self, card: Any, note: Any) -> Pin:
        pin = self.pins.get(card.id)
        if pin is not None and pin.note_mod == note.mod:
            return pin
        pin = Pin(note_mod=note.mod)
        if self.config["original_on_first_review"] and card.reps == 0:
            # First time this card is ever shown: learn it from the base text.
            # An alternate is generated meanwhile for the second showing.
            pin.first_review = True
            self.pins[card.id] = pin
            return pin
        typed = "type:cloze" in card.template().get("qfmt", "") + card.template().get("afmt", "")
        for ord_, text, src_hash in self._cloze_fields(note):
            alternates = self.cache.alternates(note.id, ord_, src_hash)  # type: ignore[union-attr]
            if typed:
                alternates = [a for a in alternates if cloze.same_ordinal_order(text, a.text)]
            chosen = choose(alternates)
            if chosen is not None:
                pin.fields[ord_] = (src_hash, chosen.text, chosen.shown == 0)
        if len(self.pins) >= MAX_PINS:
            self.pins.pop(next(iter(self.pins)))
        self.pins[card.id] = pin
        return pin

    def _render(self, card: Any, note: Any, rewritten: dict[int, str]) -> Any:
        clone = copy.copy(note)
        clone.fields = list(note.fields)
        for ord_, text in rewritten.items():
            clone.fields[ord_] = text
        # Second opinion from Anki's own parser: same cloze numbers or no deal.
        if sorted(clone.cloze_numbers_in_fields()) != sorted(note.cloze_numbers_in_fields()):
            raise ValueError("cloze numbers differ")
        # Anki looks up the existing card by the template's "ord". A cloze
        # notetype has one template (ord 0) for all its cards, so without this
        # every card would render as cloze 1.
        template = dict(card.template(), ord=card.ord)
        ctx = TemplateRenderContext.from_card_layout(
            clone, card, notetype=note.note_type(), template=template, fill_empty=False
        )
        self._rendering = True
        try:
            return ctx.render()
        finally:
            self._rendering = False

    # -- review events ---------------------------------------------------------------------
    def on_show_question(self, card: Any) -> None:
        self.update_button()
        self.prefetch()

    def on_show_answer(self, card: Any) -> None:
        self.update_button()

    def button_state(self) -> dict[str, Any]:
        """The bottom-bar button: offered only while the card on screen is rephrased."""
        shown = self.last_render.get("shown")
        reviewer = mw.reviewer
        current = reviewer is not None and reviewer.card is not None and self.last_render.get("card") == reviewer.card.id
        visible = bool(self.config["show_original_button"]) and current and shown in ("new", "repeat", "original (toggled)")
        base = shown == "original (toggled)"
        key = self.config["show_original_shortcut"]
        return {
            "visible": visible,
            "label": "Rephrased" if base else "Base card",
            "title": ("Back to the rephrased wording" if base else "Show the note's own wording")
            + (f" (shortcut: {key})" if key else ""),
        }

    def update_button(self) -> None:
        try:
            reviewer = mw.reviewer
            if mw.state != "review" or reviewer is None:
                return
            reviewer.bottom.web.eval(BUTTON_JS % (TOGGLE_MESSAGE, json.dumps(self.button_state())))
        except Exception:
            self.errors += 1

    def on_answer(self, reviewer: Any, card: Any, ease: int) -> None:
        try:
            self.showing_original.discard(card.id)
            pin = self.pins.pop(card.id, None)
            if pin is None or self.cache is None:
                return
            for ord_, (src_hash, text, _new) in pin.fields.items():
                self.cache.mark_shown(card.nid, ord_, src_hash, text)
            # The wording just reviewed is used up: have the next one made now,
            # not when the card comes round again.
            chat = self._chat_fn() if self.enabled and self.engine is not None else None
            if chat is not None:
                self._ensure_rewrite(card.nid, card.ord, chat)
        except Exception:
            self.errors += 1

    def on_state_change(self, new_state: str, old_state: str) -> None:
        if new_state in ("overview", "review"):
            self.prefetch()

    def toggle_original(self) -> None:
        reviewer = mw.reviewer
        if mw.state != "review" or reviewer is None or reviewer.card is None:
            return
        cid = reviewer.card.id
        if cid in self.showing_original:
            self.showing_original.discard(cid)
        else:
            self.showing_original.add(cid)
        self.redraw()

    def redraw(self) -> None:
        reviewer = mw.reviewer
        if mw.state != "review" or reviewer is None or reviewer.card is None:
            return
        try:
            reviewer._redraw_current_card()
        except Exception:
            self.errors += 1

    def on_js_message(self, handled: tuple[bool, Any], message: str, context: Any) -> tuple[bool, Any]:
        if message != TOGGLE_MESSAGE:
            return handled
        self.toggle_original()
        return (True, None)

    def on_state_shortcuts(self, state: str, shortcuts: list[tuple[str, Any]]) -> None:
        key = self.config["show_original_shortcut"]
        if state == "review" and key:
            shortcuts.append((key, self.toggle_original))

    def _refresh_shortcuts(self) -> None:
        if mw.state == "review" and mw.reviewer is not None:
            try:
                mw.clearStateShortcuts()
                mw.setStateShortcuts(mw.reviewer._shortcutKeys())
            except Exception:
                pass

    # -- generating ---------------------------------------------------------------------------
    def _chat_fn(self) -> Any:
        key = self.secrets.get()
        if not key:
            return None
        cfg = self.config
        client = OpenRouterClient(key, base_url=cfg["api_base"], timeout=float(cfg["timeout_seconds"]))
        model, temperature, effort = cfg["model"], float(cfg["temperature"]), cfg["reasoning_effort"]

        def chat(messages: list[dict[str, str]], max_tokens: int) -> str:
            return client.chat(
                model, messages, temperature=temperature, max_tokens=max_tokens, reasoning_effort=effort
            )

        def checker(messages: list[dict[str, str]], max_tokens: int) -> str:
            # Same model, no randomness.
            return client.chat(
                model, messages, temperature=0.0, max_tokens=max_tokens, reasoning_effort=effort
            )

        chat.check = checker if cfg["check_rewording"] else None  # type: ignore[attr-defined]
        chat.math_check = checker if cfg["vary_math_numbers"] else None  # type: ignore[attr-defined]
        return chat

    def prefetch(self) -> None:
        """Make sure the card on screen and the next ``prefetch_cards`` cards of
        the current deck each have an unseen alternate waiting."""
        try:
            if not self.enabled or self.cache is None or self.engine is None or mw.col is None:
                return
            count = int(self.config["prefetch_cards"])
            if count <= 0 and mw.state != "review":
                return
            chat = self._chat_fn()
            if chat is None:
                return
            # The queue's first entry is the card on screen during review.
            queued = mw.col.sched.get_queued_cards(fetch_limit=count + 1)
            seen: set[int] = set()
            for entry in queued.cards:
                nid = entry.card.note_id
                if nid in seen:
                    continue
                seen.add(nid)
                self._ensure_rewrite(nid, entry.card.template_idx, chat)
        except Exception:
            self.errors += 1

    def _ensure_rewrite(self, nid: int, template_idx: int, chat: Any) -> None:
        try:
            note = mw.col.get_note(nid)
            notetype = note.note_type()
        except Exception:
            return
        if notetype["type"] != MODEL_CLOZE:
            tmpls = notetype["tmpls"]
            idx = template_idx
            if idx >= len(tmpls) or "cloze:" not in tmpls[idx]["qfmt"]:
                return
        cfg = self.config
        # What the card on screen displays, if it is a card of this note.
        current = mw.reviewer.card if mw.state == "review" and mw.reviewer is not None else None
        pin = self.pins.get(current.id) if current is not None and current.nid == note.id else None
        for ord_, text, src_hash in self._cloze_fields(note):
            key = (note.id, ord_, src_hash)
            if key in self._ineligible:
                continue
            alternates = self.cache.alternates(note.id, ord_, src_hash)  # type: ignore[union-attr]
            on_screen = pin.fields[ord_][1] if pin is not None and ord_ in pin.fields else None
            if not needs_more(alternates, int(cfg["max_alternates"]), on_screen):
                continue
            self.engine.submit(  # type: ignore[union-attr]
                key,
                text,
                chat,
                self._on_generated,
                # Always rewrite the base text; earlier alternates are only
                # listed so the model produces something different.
                avoid=[a.text for a in alternates] or None,
                check=getattr(chat, "check", None),
                math_check=getattr(chat, "math_check", None),
                max_attempts=int(cfg["max_attempts"]),
                min_words=int(cfg["min_words"]),
                max_chars=int(cfg["max_chars"]),
            )

    def _on_generated(self, key: Any, result: Result) -> None:
        if self.cache is None:  # profile closed while the call was in flight
            return
        nid, ord_, src_hash = key
        if result.kind == "unsupported":
            self._ineligible.add(key)
        if result.ok:
            try:
                # The prompt listed the stored alternates and the engine has
                # already rejected repeats of them; check the store once more
                # in case it changed while the call was running.
                stored = self.cache.alternates(nid, ord_, src_hash)
                if any(cloze.same_wording(result.text, a.text) for a in stored):  # type: ignore[arg-type]
                    return
                self.cache.add(
                    nid, ord_, src_hash, result.text, int(self.config["max_alternates"])  # type: ignore[arg-type]
                )
            except Exception:
                self.errors += 1

    # -- settings dialog helpers ----------------------------------------------------------------
    def status_text(self) -> str:
        lines = []
        if self.engine is not None:
            s = self.engine.stats
            lines.append(
                f"This session: {s['ok']} rewrites made, {s['invalid']} rejected by validation, "
                f"{s['api']} failed API calls, {self.engine.pending()} in progress."
            )
            if self.engine.last_error:
                lines.append(f"Last problem: {self.engine.last_error}")
        if self.cache is not None:
            lines.append(
                f"Stored: {self.cache.count()} alternates for {self.cache.count_notes()} note fields."
            )
        return "\n".join(lines)


_rephraser: Rephraser | None = None


def rephraser() -> Rephraser:
    assert _rephraser is not None
    return _rephraser


def open_settings() -> None:
    from .settings_dialog import SettingsDialog

    SettingsDialog(rephraser(), mw).exec()


def register(module: str) -> None:
    global _rephraser
    _rephraser = r = Rephraser(module)
    mw.addonManager.setConfigAction(module, open_settings)

    def on_main_window_init() -> None:
        action = QAction("Cloze Rephraser…", mw)
        action.triggered.connect(lambda: open_settings())
        mw.form.menuTools.addAction(action)
        # Registered here, after every add-on has loaded, so that our hook
        # runs last and other add-ons' render hooks see the rewritten card
        # exactly once (inside our inner render).
        anki_hooks.card_did_render.append(r.on_card_did_render)

    gui_hooks.main_window_did_init.append(on_main_window_init)
    gui_hooks.profile_did_open.append(r.open)
    gui_hooks.profile_will_close.append(r.close)
    gui_hooks.reviewer_did_show_question.append(r.on_show_question)
    gui_hooks.reviewer_did_show_answer.append(r.on_show_answer)
    gui_hooks.reviewer_did_answer_card.append(r.on_answer)
    gui_hooks.state_did_change.append(r.on_state_change)
    gui_hooks.state_shortcuts_will_change.append(r.on_state_shortcuts)
    gui_hooks.webview_did_receive_js_message.append(r.on_js_message)
