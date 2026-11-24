"""Start a second, independent Anki on a given base folder.

Anki normally hands off to an already running instance; a different
single-instance key keeps this one separate from the user's Anki.
"""

import sys

import aqt

aqt.AnkiApp.KEY = "anki-cloze-rephraser-e2e"
sys.argv = ["anki", "-b", sys.argv[1], "-p", "ankilatro test"]
aqt.run()
