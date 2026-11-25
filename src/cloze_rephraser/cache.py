"""Alternate-wording store (SQLite, in ``user_files``). Main thread only.

Each (note, field) owns a list of alternates, all generated from the note's
own field text (the base), never from another alternate. ``src_hash`` ties
them to the exact base text, so editing the note discards them.

``shown`` counts completed reviews that displayed the alternate; ``last``
marks the one displayed most recently.
"""

from __future__ import annotations

import random
import sqlite3
import time
from typing import NamedTuple


class Alternate(NamedTuple):
    text: str
    shown: int
    last: bool


def choose(alternates: list[Alternate], rng: random.Random | None = None) -> Alternate | None:
    """Which alternate to display for a new showing of the card.

    An alternate that has never been reviewed goes first (oldest first), so
    while the list is still filling every review gets new wording. Once all
    have been seen, pick at random, avoiding an immediate repeat.
    """
    if not alternates:
        return None
    unseen = [a for a in alternates if a.shown == 0]
    if unseen:
        return unseen[0]
    pool = [a for a in alternates if not a.last] or alternates
    return (rng or random).choice(pool)


def needs_more(alternates: list[Alternate], max_alternates: int, on_screen: str | None = None) -> bool:
    """Generate another one? Only while below the cap, and only to keep one
    unseen alternate in hand for the next review.

    ``on_screen`` is the alternate being displayed right now. It is used up
    even though its review is not answered yet, so its successor is made
    while the card is still on screen rather than at the next showing."""
    if len(alternates) >= max_alternates:
        return False
    return not any(a.shown == 0 and a.text != on_screen for a in alternates)


class Cache:
    def __init__(self, path: str, owner: str = "") -> None:
        # ``owner`` names the Anki profile whose notes the rows belong to.
        # The file is shared by all profiles, and the launch check must only
        # delete rows of the profile whose collection it looked at.
        self.owner = owner
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS alternates ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " nid INTEGER NOT NULL, ord INTEGER NOT NULL, src_hash TEXT NOT NULL,"
            " text TEXT NOT NULL, shown INTEGER NOT NULL DEFAULT 0,"
            " last INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL)"
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS alternates_note ON alternates (nid, ord)")
        columns = [row[1] for row in self._db.execute("PRAGMA table_info(alternates)")]
        if "owner" not in columns:  # stores made before the launch check
            self._db.execute("ALTER TABLE alternates ADD COLUMN owner TEXT")
        self._db.commit()

    def prune(self, existing_notes) -> int:
        """Delete the alternates of notes that are gone. Returns rows deleted.

        ``existing_notes(nids)`` returns which of the given note ids are in
        the open collection. Rows of notes found there are marked as this
        profile's; rows of this profile whose note is missing are deleted.
        Rows that belong to another profile, or to none yet, are left alone.
        """
        nids = [row[0] for row in self._db.execute("SELECT DISTINCT nid FROM alternates")]
        present = set(existing_notes(nids)) if nids else set()
        deleted = 0
        for nid in nids:
            if nid in present:
                self._db.execute(
                    "UPDATE alternates SET owner=? WHERE nid=? AND owner IS NOT ?",
                    (self.owner, nid, self.owner),
                )
            else:
                deleted += self._db.execute(
                    "DELETE FROM alternates WHERE nid=? AND owner=?", (nid, self.owner)
                ).rowcount
        self._db.commit()
        return deleted

    def alternates(self, nid: int, ord: int, src_hash: str) -> list[Alternate]:
        rows = self._db.execute(
            "SELECT text, shown, last FROM alternates"
            " WHERE nid=? AND ord=? AND src_hash=? ORDER BY id",
            (nid, ord, src_hash),
        ).fetchall()
        return [Alternate(text, shown, bool(last)) for text, shown, last in rows]

    def add(self, nid: int, ord: int, src_hash: str, text: str, max_alternates: int) -> bool:
        """Store a new alternate. False when the list is full or has it already."""
        # Alternates made from an older version of the field are useless now.
        self._db.execute(
            "DELETE FROM alternates WHERE nid=? AND ord=? AND src_hash<>?", (nid, ord, src_hash)
        )
        existing = self.alternates(nid, ord, src_hash)
        added = len(existing) < max_alternates and all(a.text != text for a in existing)
        if added:
            self._db.execute(
                "INSERT INTO alternates (nid, ord, src_hash, text, created, owner) VALUES (?, ?, ?, ?, ?, ?)",
                (nid, ord, src_hash, text, int(time.time()), self.owner),
            )
        self._db.commit()
        return added

    def mark_shown(self, nid: int, ord: int, src_hash: str, text: str) -> None:
        """A review that displayed ``text`` was answered."""
        self._db.execute(
            "UPDATE alternates SET last=0 WHERE nid=? AND ord=? AND src_hash=?", (nid, ord, src_hash)
        )
        self._db.execute(
            "UPDATE alternates SET shown=shown+1, last=1"
            " WHERE nid=? AND ord=? AND src_hash=? AND text=?",
            (nid, ord, src_hash, text),
        )
        self._db.commit()

    def count_notes(self) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM (SELECT DISTINCT nid, ord FROM alternates)")
        return int(row.fetchone()[0])

    def count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM alternates").fetchone()[0])

    def clear(self) -> None:
        self._db.execute("DELETE FROM alternates")
        self._db.commit()

    def close(self) -> None:
        try:
            self._db.close()
        except sqlite3.Error:
            pass
