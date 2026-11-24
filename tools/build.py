"""Package the add-on as dist/cloze_rephraser.ankiaddon (a zip Anki can
install via Tools -> Add-ons -> Install from file)."""

from __future__ import annotations

import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "cloze_rephraser")
OUT = os.path.join(ROOT, "dist", "cloze_rephraser.ankiaddon")
SKIP_DIRS = {"__pycache__"}
SKIP_FILES = {"meta.json", "secret.json", "cache.sqlite3"}

os.makedirs(os.path.dirname(OUT), exist_ok=True)
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for folder, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in sorted(files):
            if name in SKIP_FILES or name.endswith((".pyc", ".tmp", "-wal", "-shm")):
                continue
            path = os.path.join(folder, name)
            z.write(path, os.path.relpath(path, SRC).replace(os.sep, "/"))
    print("wrote", OUT)
    for name in z.namelist():
        print("  ", name)
