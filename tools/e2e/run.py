"""End-to-end test in a real Anki, isolated from your own profiles.

    python tools/e2e/run.py [path to a collection.anki2 to copy]

Creates ./e2e_run (a throwaway Anki base folder with a copy of the given
collection plus test notes of several cloze note types), starts a fake
OpenRouter on localhost, opens a second Anki window on that folder, reviews
the test deck automatically and checks what was on screen. Nothing is
written to %APPDATA%\\Anki2 and the Anki you have open is left alone.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

import fake_openrouter  # noqa: E402

from cloze_rephraser import cloze  # noqa: E402

ANKI_PY = os.path.join(os.environ["LOCALAPPDATA"], "AnkiProgramFiles", ".venv", "Scripts", "python.exe")
BASE = os.path.join(ROOT, "e2e_run")
MARK = "Put differently (v"

failures: list[str] = []


def check(cond: bool, what: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        failures.append(what)


def main() -> int:
    source = sys.argv[1] if len(sys.argv) > 1 else ""
    shutil.rmtree(BASE, ignore_errors=True)
    log: list[dict] = []
    checks: list[str] = []
    server = fake_openrouter.start(log, checks)
    api_base = f"http://127.0.0.1:{server.server_address[1]}/api/v1"
    subprocess.run(
        [ANKI_PY, os.path.join(HERE, "prepare.py"), BASE, source,
         os.path.join(ROOT, "src", "cloze_rephraser"), os.path.join(HERE, "driver_addon"), api_base],
        check=True,
    )
    with open(os.path.join(BASE, "anki_output.log"), "w", encoding="utf-8") as out:
        try:
            subprocess.run([ANKI_PY, os.path.join(HERE, "launch.py"), BASE], stdout=out, stderr=subprocess.STDOUT, timeout=300)
        except subprocess.TimeoutExpired:
            failures.append("Anki did not finish within 300 s")
    server.shutdown()

    output = open(os.path.join(BASE, "anki_output.log"), encoding="utf-8", errors="replace").read()
    report_path = os.path.join(BASE, "e2e_out", "report.json")
    if not os.path.exists(report_path):
        print(output[-3000:])
        print("FAIL: no report written")
        return 1
    report = json.load(open(report_path, encoding="utf-8"))
    snapshot = json.load(open(os.path.join(BASE, "snapshot.json"), encoding="utf-8"))

    print("Start-up")
    check(report.get("addon_loaded") is True, "add-on is loaded and enabled")
    check("Traceback" not in output and "cloze_rephraser" not in output, "no errors on Anki's console")
    check(not report["errors"], "test driver ran to the end")
    check(report["render_errors"] == 0, "no exceptions swallowed inside the add-on")

    print("Notes")
    check(report["notes_after"] == snapshot, "every note is byte-for-byte unchanged (fields and mod time)")

    shows = report["showings"]
    by_pass = {p: [s for s in shows if s["pass"] == p] for p in (1, 2, 3, 4, 5)}
    print(f"Cards shown: {[len(v) for v in by_pass.values()]} per pass")
    check(report["prefetched_at_overview"] >= 1, "an alternate was generated before the first card was shown")

    supported = ("Insulin", "derivative", "mitochondrion", "slope")
    print("First showing of a new card (pass 1)")
    first = [s for s in by_pass[1] if any(w in s["base"] for w in supported)]
    check(len(first) == 6 and all(s["shown"] == "original (first review)" and MARK not in s["q_text"] + s["a_text"] for s in first),
          f"never-reviewed cards show the original text ({len(first)} cards)")
    check(all("show original" not in s["q_text"] for s in first), "no toggle link on an original card")

    # Saving the settings dialog at the end changes key and model and triggers
    # a prefetch with them; keep those calls apart from the review passes.
    after_save = [e for e in log if e["auth"] != "Bearer sk-fake-e2e-key"]
    log[:] = [e for e in log if e["auth"] == "Bearer sk-fake-e2e-key"]

    print("Supported cloze note types (second showing, pass 2)")
    for s in by_pass[2]:
        base = s["base"]
        if not any(w in base for w in supported):
            continue
        label = f'{s["notetype"]} card {s["ord"] + 1}'
        active = [c for c in cloze.all_clozes(base) if c.ordinal == s["ord"] + 1][0]
        answer = cloze.plain_text(active.answer).replace("\\(", "").replace("\\)", "")
        check(s["shown"] in ("new", "repeat"), f"{label}: rephrased text was displayed ({s['shown']})")
        check(MARK in s["q_text"] and MARK in s["a_text"], f"{label}: front and back both show the rephrased sentence")
        q_version = s["q_text"].split(MARK)[1][:1]
        check(q_version == s["a_text"].split(MARK)[1][:1], f"{label}: front and back show the same alternate")
        hint = f"[{active.hint}]" if active.hint else "[...]"
        check(hint in s["q_text"], f"{label}: deletion hidden on the front as {hint}")
        if "frac" not in base and "2x" not in base:
            check(answer not in s["q_text"].replace(hint, ""), f"{label}: answer not visible on the front")
            check(answer in s["a_text"], f"{label}: answer revealed on the back")
        check('class="cloze"' in s["q_html"] and f'data-ordinal="{s["ord"] + 1}"' in s["q_html"], f"{label}: same cloze number active")
        check("show original" in s["q_text"], f"{label}: 'show original' link present")

    print("Third showing (pass 3)")
    ver = lambda s: s["q_text"].split(MARK)[1][:1] if MARK in s["q_text"] else "-"
    # Alternates belong to the note, so "previous" is per note: sibling cards share them.
    last_for_note: dict = {}
    fresh = []
    for s in by_pass[2] + by_pass[3]:
        if any(w in s["base"] for w in supported):
            if s["pass"] == 3:
                fresh.append(ver(s) in ("1", "2") and ver(s) != last_for_note.get(s["note"]))
            last_for_note[s["note"]] = ver(s)
    check(len(fresh) == 6 and all(fresh),
          f"no note shows the wording of its previous review again ({len(fresh)} cards)")
    single = [s for s in by_pass[3] if s["notetype"] in ("Cloze+", "Cloze-MileDown")]
    check(len(single) == 2 and all(s["shown"] == "new" and ver(s) == "2" for s in single),
          "a note's third showing has a second, new wording ready")

    print("MathJax and HTML")
    math = [s for s in by_pass[2] if "derivative" in s["base"]][0]
    check("<b>power rule</b>" in math["q_html"], "bold tag kept")
    check("mjx-container" in math["q_html"] or "MathJax" in math["q_html"], "MathJax rendered on the rephrased card")
    check("\\(" not in math["q_text"], "no raw MathJax delimiters left on screen")
    check("Calculus basics" in math["a_text"] and "RephraserE2E" in math["a_text"], "other fields and {{Deck}} still render")
    typed = [s for s in by_pass[2] if "mitochondrion" in s["base"]][0]
    check("typeans" in typed["q_html"], "type-in-the-answer box still present")

    print("Show original")
    t = [s for s in shows if "toggled_text" in s]
    check(len(t) == 1, "toggle exercised once")
    if t:
        t = t[0]
        check(MARK not in t["toggled_text"] and "show rephrased" in t["toggled_text"], "shortcut action shows the original text")
        check(t["toggled_shown"] == "original (toggled)", "add-on reports original shown")
        check(MARK in t["untoggled_text"], "clicking the on-card link switches back to the rephrased text")
        check(t["button"] == "visible|Base card|left", f"'Base card' button at the bottom left, next to Edit ({t['button']})")
        check(MARK not in t["button_text"] and t["button_toggled"] == "visible|Rephrased|left",
              f"clicking it shows the base card and relabels the button ({t['button_toggled']})")
        check(MARK in t["button_back_text"], "clicking it again shows the rephrased card")
    check(all(s["button"].startswith("hidden") for s in shows if s["shown"].startswith("original")),
          "button hidden on cards that are not rephrased")

    print("Fallbacks")
    for word, why in (("FAILTOKEN", "invalid model output"), ("FAILHTTP", "HTTP 500"), ("SLOWCALL", "timeout"),
                      ("image-occlusion", "image occlusion"), ("capital of France", "non-cloze note")):
        rows = [s for s in shows if word in s["base"]]
        check(bool(rows) and all(MARK not in s["q_text"] + s["a_text"] and s["shown"].startswith("original") for s in rows),
              f"{why}: original card shown every time ({len(rows)} showings)")
    check(not any(e["text"].count("image-occlusion") for e in log), "image occlusion text never sent to the model")
    check(sum(1 for e in log if "FAILTOKEN" in e["text"]) == 3, "invalid output retried twice, then given up (3 calls)")
    check(len(checks) >= 8 and all("Original:" in c and "Reworded:" in c and "[[" not in c and "{{c" not in c for c in checks),
          f"every accepted rewording went through the grammar and meaning check ({len(checks)} check calls)")
    check(sum(1 for e in log if "FAILHTTP" in e["text"]) == 2, "HTTP 500 retried once, then given up (2 calls)")
    check(sum(1 for e in log if "SLOWCALL" in e["text"]) == 1, "timed-out call not repeated")

    print("Alternates policy (max_alternates = 2)")
    good_calls = [e for e in log if not any(w in e["text"] for w in ("FAIL", "SLOW"))]
    check(all(MARK not in e["text"] for e in good_calls), "model always given the base text, never an alternate")
    per_note = {}
    for e in good_calls:
        per_note.setdefault(e["text"], []).append(e["version"])
    check(len(per_note) == 4 and all(v == [1, 2] for v in per_note.values()),
          f"exactly 2 alternates generated per note, then no more calls ({sorted(per_note.values())})")
    check(all(len(v) == 2 for k, v in report["alternates"].items() if v), "2 alternates stored per rephrased note")
    p = {x["pass"]: x for x in report["passes"]}
    check(p[4]["stats_before"]["ok"] == p[5]["stats_after"]["ok"], "passes 4 and 5 made no successful new calls (list full)")
    late = [s for s in by_pass[4] + by_pass[5] if any(w in s["base"] for w in supported)]
    check(bool(late) and all(s["shown"] == "repeat" and MARK in s["q_text"] for s in late),
          f"once full, stored alternates are reused ({len(late)} showings)")
    versions = {s["q_text"].split(MARK)[1][:1] for s in late}
    check(versions == {"1", "2"}, f"both stored alternates come up in rotation ({sorted(versions)})")
    check(bool(log), "API key sent as Bearer token")
    check(all(e["version"] == 1 or "already seen" in e.get("avoid", "") for e in log) and
          any(e["version"] == 2 for e in log), "prompt for a second alternate lists the stored one")
    check(all(e["auth"] == "Bearer sk-or-v1-e2e-typed-0000" and e["model"] == "some/other-model" for e in after_save),
          f"key and model changed in the dialog are used straight away ({len(after_save)} calls)")
    check(all(e["model"] == "~deepseek/deepseek-flash-latest" for e in log), "default model ID sent")

    print("Settings dialog")
    st = report.get("settings", {})
    check(st.get("key_saved") is True, "typed API key saved to the secret store")
    check(st.get("model") == "some/other-model" and st.get("max_alternates") == 7, "model and alternates count saved")
    check("e2e-typed" not in st.get("meta_json", "x") and "some/other-model" in st.get("meta_json", ""),
          "config written to meta.json without the API key")

    print("Deleted notes")
    pr = report.get("prune", {})
    check(pr.get("pruned", 0) >= 1 and pr.get("victim_rows") == 0,
          f"launch check deleted the alternates of a deleted note ({pr.get('pruned')} rows)")
    check(pr.get("after") == pr.get("before", 0) - pr.get("pruned", 0) and pr.get("after", 0) > 0,
          f"alternates of existing notes kept ({pr.get('after')} rows)")

    print(f"\n{len(failures)} failure(s). Report and screenshots: {os.path.join(BASE, 'e2e_out')}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
