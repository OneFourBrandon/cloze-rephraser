"""Build a throwaway Anki base folder for the end-to-end run.

Run with Anki's Python. Arguments: <base dir> <source collection.anki2 or "">
<add-on source dir> <driver add-on dir> <api base url> [real]

Nothing outside <base dir> is written. The source collection is only read
(copied).
"""

from __future__ import annotations

import json
import os
import shutil
import sys

from anki.collection import Collection
from aqt.profiles import ProfileManager

PROFILE = "ankilatro test"
DECK = "RephraserE2E"

base, source, addon_src, driver_src, api_base = sys.argv[1:6]
real = len(sys.argv) > 6 and sys.argv[6] == "real"

os.makedirs(base)
pm = ProfileManager(base)
pm.setupMeta()
pm.meta.update(firstRun=False, defaultLang="en_US", updates=False, check_for_updates=False)
pm.create(PROFILE)
pm.load(PROFILE)
pm.profile["autoSync"] = False
pm.profile["syncKey"] = None
pm.save()
pm.db.close()

profile_dir = os.path.join(base, PROFILE)
os.makedirs(os.path.join(profile_dir, "collection.media"), exist_ok=True)
col_path = os.path.join(profile_dir, "collection.anki2")
if source:
    shutil.copy(source, col_path)

col = Collection(col_path)
deck_id = col.decks.id(DECK)
conf = col.decks.config_dict_for_deck_id(deck_id)
conf["new"]["perDay"] = 9999
conf["rev"]["perDay"] = 9999
conf["new"]["bury"] = False
col.decks.update_config(conf)


def clone_cloze(name: str, extra_fields: list[str], qfmt: str, afmt: str) -> dict:
    model = col.models.copy(col.models.by_name("Cloze"), add=False)
    model["name"] = name
    for f in extra_fields:
        col.models.add_field(model, col.models.new_field(f))
    model["tmpls"][0]["qfmt"] = qfmt
    model["tmpls"][0]["afmt"] = afmt
    col.models.add(model)
    return col.models.by_name(name)


def add(model_name: str, **fields: str) -> None:
    note = col.new_note(col.models.by_name(model_name))
    for k, v in fields.items():
        note[k] = v
    col.add_note(note, deck_id)


clone_cloze(
    "Cloze+",
    ["Extra", "Source"],
    '<div class="clz">{{cloze:Text}}</div>',
    '<div class="clz">{{cloze:Text}}</div><hr id=answer><div class="extra">{{Extra}}</div><small>{{Source}} / {{Deck}}</small>',
)
clone_cloze(
    "AnkiGPT Cloze",
    ["Mnemonic"],
    "{{cloze:Text}}<br>{{type:cloze:Text}}",
    "{{cloze:Text}}<br>{{type:cloze:Text}}<br>{{Mnemonic}}",
)
clone_cloze(
    "Cloze-MileDown",
    ["Lecture Notes"],
    "<div id=text>{{cloze:Text}}</div>",
    "<div id=text>{{cloze:Text}}</div><hr id=answer><div id=notes>{{Lecture Notes}}</div>",
)

# Order matters: this is the review order.
add("Cloze", Text="{{c1::Insulin::hormone}} is secreted by the {{c2::beta cells}} of the pancreas.")
add(
    "Cloze+",
    Text=r"The derivative of \(x^2\) is {{c1::\(2x\)}} by the <b>power rule</b>.",
    Extra="Calculus basics",
    Source="Stewart",
)
add(
    "AnkiGPT Cloze",
    Text="The {{c1::mitochondrion, site of {{c2::ATP}} synthesis::organelle}} has two membranes.",
    Mnemonic="powerhouse",
)
add(
    "Cloze-MileDown",
    **{
        "Text": r"The slope of the line equals {{c1::\frac{a}{b}}} in this <i>example</i>.",
        "Lecture Notes": "Lecture 3",
    },
)
if not real:
    add("Cloze", Text="FAILTOKEN case: the {{c1::liver}} stores glycogen for later use.")
    add("Cloze", Text="FAILHTTP case: the {{c1::spleen}} filters old red blood cells.")
    add("Cloze", Text="SLOWCALL case: the {{c1::kidney}} filters blood to make urine.")
add(
    "Image Occlusion",
    Occlusion="{{c1::image-occlusion:rect:left=.1:top=.2:width=.3:height=.3}}",
    Image='<img src="missing.png">',
    Header="Label the part",
)
add("Basic", Front="What is the capital of France?", Back="Paris")

snapshot = {
    str(nid): [mod, flds]
    for nid, mod, flds in col.db.all("select id, mod, flds from notes")
}
col.close()

addons = os.path.join(base, "addons21")
dest = os.path.join(addons, "cloze_rephraser")
shutil.copytree(addon_src, dest, ignore=shutil.ignore_patterns("__pycache__", "meta.json", "user_files"))
os.makedirs(os.path.join(dest, "user_files"))
config = {"api_base": api_base, "max_alternates": 2, "timeout_seconds": 4}
if real:
    config = {"max_alternates": 2}
with open(os.path.join(dest, "meta.json"), "w", encoding="utf-8") as f:
    json.dump({"name": "Cloze Rephraser", "config": config}, f)
if not real:
    with open(os.path.join(dest, "user_files", "secret.json"), "w", encoding="utf-8") as f:
        json.dump({"openrouter_api_key": "sk-fake-e2e-key"}, f)
shutil.copytree(driver_src, os.path.join(addons, "zz_e2e_driver"), ignore=shutil.ignore_patterns("__pycache__"))
with open(os.path.join(base, "snapshot.json"), "w", encoding="utf-8") as f:
    json.dump(snapshot, f)
print("prepared", base)
