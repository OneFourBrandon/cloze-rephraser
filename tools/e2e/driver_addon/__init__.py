"""Test-only add-on: drives the reviewer in the throwaway profile and writes
what was actually on screen to report.json. Never installed for real use."""

from __future__ import annotations

import json
import os
import sys
import time
import traceback

from aqt import gui_hooks, mw
from aqt.qt import QTimer

BASE = mw.pm.base
OUT = os.path.join(BASE, "e2e_out")
os.makedirs(OUT, exist_ok=True)
REAL = os.path.exists(os.path.join(BASE, "real_mode"))
PASSES = 3 if REAL else 5
report: dict = {"showings": [], "errors": [], "passes": []}


def rephraser():
    return sys.modules["cloze_rephraser"].addon.rephraser()


def wait_until(cond, timeout=20.0, step=100):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        yield step
    return True


def eval_js(web, js):
    box = {}
    web.evalWithCallback(js, lambda v: box.update(v=v))
    yield from wait_until(lambda: "v" in box, 5)
    return box.get("v")


def qa(reviewer):
    text = yield from eval_js(reviewer.web, "document.getElementById('qa').innerText")
    html = yield from eval_js(reviewer.web, "document.getElementById('qa').innerHTML")
    return text or "", html or ""


def idle():
    """No rewrite in flight (in real use the reading time covers this)."""
    r = rephraser()
    return r.engine is not None and r.engine.pending() == 0


def shot(name):
    mw.grab().save(os.path.join(OUT, name))


BTN = """(function () {
  var b = document.getElementById('cloze-rephraser-btn');
  if (!b) return 'missing';
  var edit = document.querySelector('#innertable td.stat button');
  return (b.style.display === 'none' ? 'hidden' : 'visible') + '|' + b.textContent + '|' +
    (b.parentElement === edit.parentElement && b.getBoundingClientRect().left < window.innerWidth / 3 ? 'left' : 'elsewhere');
})()"""


def script():
    yield 1500
    r = rephraser()
    col = mw.col
    deck_id = col.decks.id_for_name("RephraserE2E")
    col.decks.select(deck_id)
    card_ids = list(col.find_cards('deck:"RephraserE2E"'))
    report["addon_loaded"] = "cloze_rephraser" in [a.dir_name for a in mw.addonManager.all_addon_meta() if a.enabled]
    report["config"] = dict(r.config)

    mw.moveToState("overview")
    yield 300
    yield from wait_until(idle, 30)
    report["prefetched_at_overview"] = r.cache.count()

    toggled = False
    for pass_no in range(1, PASSES + 1):
        if pass_no in (3, 5):
            # Cards are finished for today; make them due again (throwaway copy).
            col.sched.schedule_cards_as_new(card_ids)
            mw.moveToState("overview")
            yield 300
            yield from wait_until(idle, 30)
        stats_before = dict(r.engine.stats)
        mw.moveToState("review")
        yield 500
        seen_this_pass = set()
        for _ in range(60):
            reviewer = mw.reviewer
            card = reviewer.card
            if mw.state != "review" or card is None or card.id in seen_this_pass:
                break
            seen_this_pass.add(card.id)
            yield 350
            note = card.note()
            entry = {
                "pass": pass_no,
                "card": card.id,
                "note": note.id,
                "notetype": note.note_type()["name"],
                "ord": card.ord,
                "base": note.fields[0],
                "shown": dict(r.last_render).get("shown"),
            }
            entry["q_text"], entry["q_html"] = yield from qa(reviewer)
            entry["button"] = yield from eval_js(reviewer.bottom.web, BTN)
            first_rephrased = not toggled and entry["shown"] in ("new", "repeat")
            if first_rephrased:
                shot("1_question_rephrased.png")
                r.toggle_original()
                yield 400
                entry["toggled_text"], _ = yield from qa(reviewer)
                entry["toggled_shown"] = dict(r.last_render).get("shown")
                shot("2_question_original_toggled.png")
                # Second toggle goes through the on-card link, like a click would.
                yield from eval_js(reviewer.web, "document.querySelector('.cloze-rephraser-link a').click(); 1")
                yield 400
                entry["untoggled_text"], _ = yield from qa(reviewer)
                # Third and fourth go through the bottom-bar button.
                yield from eval_js(reviewer.bottom.web, "document.getElementById('cloze-rephraser-btn').click(); 1")
                yield 400
                entry["button_text"], _ = yield from qa(reviewer)
                entry["button_toggled"] = yield from eval_js(reviewer.bottom.web, BTN)
                shot("4_bottom_bar_button.png")
                yield from eval_js(reviewer.bottom.web, "document.getElementById('cloze-rephraser-btn').click(); 1")
                yield 400
                entry["button_back_text"], _ = yield from qa(reviewer)
                toggled = True
            reviewer._getTypedAnswer()  # what pressing Space does
            yield 450
            entry["a_text"], entry["a_html"] = yield from qa(reviewer)
            if first_rephrased:
                shot("3_answer_rephrased.png")
            report["showings"].append(entry)
            yield from wait_until(idle, 30)
            reviewer._answerCard(3)
            yield 150
        report["passes"].append(
            {"pass": pass_no, "cards": len(seen_this_pass), "stats_before": stats_before, "stats_after": dict(r.engine.stats)}
        )
        yield from wait_until(idle, 30)

    report["alternates"] = {
        str(nid): [list(a) for a in r.cache.alternates(nid, 0, sys.modules["cloze_rephraser"].cloze.source_hash(col.get_note(nid).fields[0]))]
        for nid in {s["note"] for s in report["showings"]}
    }
    report["notes_after"] = {str(nid): [mod, flds] for nid, mod, flds in col.db.all("select id, mod, flds from notes")}
    report["render_errors"] = r.errors
    report["last_error"] = r.engine.last_error

    # Settings dialog: opens, saves config, stores the key outside the config.
    from cloze_rephraser.settings_dialog import SettingsDialog

    if not REAL:
        dlg = SettingsDialog(r, mw)
        dlg.show()
        yield 600
        dlg.grab().save(os.path.join(OUT, "4_settings.png"))
        dlg.key_edit.setText("sk-or-v1-e2e-typed-0000")
        dlg.model.setText("some/other-model")
        dlg.max_alternates.setValue(7)
        dlg.accept()
        yield 300
        report["settings"] = {
            "key_saved": r.secrets.get() == "sk-or-v1-e2e-typed-0000",
            "model": r.config["model"],
            "max_alternates": r.config["max_alternates"],
            "meta_json": open(os.path.join(os.path.dirname(sys.modules["cloze_rephraser"].__file__), "meta.json"), encoding="utf-8").read(),
        }

    # Launch check: delete a note that has alternates, then reopen the add-on
    # the way a profile open does.
    yield from wait_until(idle, 30)
    victim = next(int(n) for n, alts in report["alternates"].items() if alts)
    before = r.cache.count()
    mw.moveToState("deckBrowser")
    col.remove_notes([victim])
    r.close()
    r.open()
    victim_rows = r.cache._db.execute("SELECT COUNT(*) FROM alternates WHERE nid=?", (victim,)).fetchone()[0]
    report["prune"] = {"before": before, "after": r.cache.count(), "pruned": r.pruned, "victim_rows": victim_rows}


def finish():
    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    QTimer.singleShot(300, mw.unloadProfileAndExit)


def pump(gen):
    try:
        delay = next(gen)
    except StopIteration:
        return finish()
    except Exception:
        report["errors"].append(traceback.format_exc())
        return finish()
    QTimer.singleShot(int(delay), lambda: pump(gen))


gui_hooks.profile_did_open.append(lambda: pump(script()))
