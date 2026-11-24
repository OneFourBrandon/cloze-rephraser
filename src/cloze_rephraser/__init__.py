"""Cloze Rephraser: rewords cloze cards at review time so you recall the fact
instead of recognising the sentence. Display only; notes are never changed."""

from __future__ import annotations

MIN_POINT_VERSION = 250200  # Anki 25.02


def _init() -> None:
    try:
        from aqt import mw
    except ImportError:  # imported outside Anki (tests)
        return
    if mw is None:
        return
    try:
        from anki.utils import int_version

        version = int_version()
    except Exception:
        version = 0
    if version < MIN_POINT_VERSION:
        from aqt import gui_hooks
        from aqt.utils import showWarning

        gui_hooks.main_window_did_init.append(
            lambda: showWarning(
                "Cloze Rephraser needs Anki 25.02 or newer.", title="Cloze Rephraser"
            )
        )
        return
    from . import addon

    addon.register(__name__)


_init()
