"""Checks against the real Anki backend (no GUI). Skipped when the ``anki``
package is not importable; run with Anki's own Python to include them:

    %LOCALAPPDATA%\\AnkiProgramFiles\\.venv\\Scripts\\python.exe -m unittest discover -s tests -t .
"""

import os
import re
import tempfile
import unittest

try:
    from anki.collection import Collection

    from cloze_rephraser import addon, cloze
except ImportError:  # pragma: no cover
    Collection = None

FIELDS = [
    "The capital of France is {{c1::Paris}}.",
    "{{c1::Insulin::hormone}} is secreted by the {{c2::beta cells}} of the pancreas.",
    "{{c1::A}} binds {{c2::B}} and then {{c1::C::third}} follows",
    "The {{c1::mitochondrion, site of {{c2::ATP}} synthesis::organelle}} has two membranes.",
    r"The slope equals {{c1::\frac{a}{b}}} for this line.",
    r"We know \(x = {{c1::\frac{a}{b}}}\) holds and {{c2::\(E=mc^2\)}} too",
    "{{c1::a::h1::h2}} }} stray {{c3::z}}",
    "{{c0::zero}} {{c1::one}} {{c1,2::multi}}",
    "{{c1::}} empty {{c2::y}}",
    "{{c1::a {{c2::b {{c3::c {{c4::d}}}}}}}} deep",
]


def strip_style(html):
    return re.sub(r"<style>.*?</style>", "", html, flags=re.S)


@unittest.skipIf(Collection is None, "anki package not available")
class BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.col = Collection(os.path.join(cls.dir.name, "collection.anki2"))
        cls.model = cls.col.models.by_name("Cloze")
        cls.deck = cls.col.decks.id("Default")

    @classmethod
    def tearDownClass(cls):
        cls.col.close()
        cls.dir.cleanup()

    def add(self, text):
        note = self.col.new_note(self.model)
        note["Text"] = text
        self.col.add_note(note, self.deck)
        return note

    def test_parser_agrees_with_anki_on_cloze_numbers(self):
        for text in FIELDS + ["{{c1::open and {{c2::closed}} tail"]:
            note = self.col.new_note(self.model)
            note["Text"] = text
            theirs = sorted(set(note.cloze_numbers_in_fields()))
            top, ok = cloze.parse_clozes(text)
            ours = sorted({c.ordinal for t in top for c in t.walk()} - {0}) if ok else []
            self.assertEqual(ours, theirs, text)

    def test_parser_agrees_with_anki_on_hidden_text(self):
        for text in FIELDS:
            note = self.col.new_note(self.model)
            note["Text"] = text
            for c in cloze.all_clozes(text):
                if c.ordinal == 0 or c.children:
                    continue
                card = note.ephemeral_card(c.ordinal - 1)
                if r"\(x = " in text and c.ordinal == 1:
                    # Anki drops the cloze <span> inside MathJax; the text is still there.
                    self.assertIn(c.answer, card.answer(), text)
                    self.assertNotIn(c.answer, card.question(), text)
                    continue
                revealed = f'<span class="cloze" data-ordinal="{c.ordinal}">{c.answer}</span>'
                self.assertIn(revealed, card.answer(), text)
                self.assertNotIn(revealed, card.question(), text)
                if c.hint is not None:
                    self.assertIn(f"[{c.hint}]", card.question(), text)

    def render(self, card, note, fields):
        r = addon.Rephraser.__new__(addon.Rephraser)
        r._rendering = False
        return r._render(card, note, fields)

    def test_unchanged_fields_render_exactly_like_anki(self):
        note = self.add(FIELDS[1])
        for card in note.cards():
            out = self.render(card, note, {})
            theirs = card.render_output(reload=True)
            self.assertEqual(out.question_text, theirs.question_text)
            self.assertEqual(out.answer_text, theirs.answer_text)
        self.assertEqual(len(note.cards()), 2)

    def test_rewritten_field_renders_both_sides_and_leaves_note_alone(self):
        src = FIELDS[1]
        note = self.add(src)
        rewritten = cloze.restore(
            cloze.build_template(src), "In the pancreas, the [[2:beta cells]] release [[1:Insulin]]."
        )
        c1, c2 = sorted(note.cards(), key=lambda c: c.ord)

        out = self.render(c1, note, {0: rewritten})
        q, a = strip_style(out.question_text), strip_style(out.answer_text)
        self.assertIn("In the pancreas, the", q)
        self.assertIn(">[hormone]</span>", q)  # c1 hidden, hint kept
        self.assertNotIn(">Insulin<", q)
        self.assertIn(">beta cells</span>", q)  # the other deletion is revealed
        self.assertIn("In the pancreas, the", a)  # back uses the same sentence
        self.assertIn('<span class="cloze" data-ordinal="1">Insulin</span>', a)

        out = self.render(c2, note, {0: rewritten})
        q, a = strip_style(out.question_text), strip_style(out.answer_text)
        self.assertIn('data-cloze="beta&#x20;cells" data-ordinal="2">[...]</span>', q)
        self.assertIn('<span class="cloze" data-ordinal="2">beta cells</span>', a)

        # Display only: the note object and the stored note are untouched.
        self.assertEqual(note["Text"], src)
        self.assertEqual(self.col.get_note(note.id)["Text"], src)
        self.assertEqual(self.col.get_card(c1.id).question(), c1.question())
        self.assertIn("is secreted by", self.col.get_card(c1.id).question())

    def test_render_refuses_changed_cloze_numbers(self):
        note = self.add(FIELDS[1])
        card = note.cards()[0]
        with self.assertRaises(ValueError):
            self.render(card, note, {0: "Only {{c1::Insulin}} is left in this sentence."})

    def test_mathjax_rewrite_renders(self):
        src = FIELDS[4]
        note = self.add(src)
        rewritten = cloze.restore(cloze.build_template(src), r"For this line, [[1:\frac{a}{b}]] is the slope.")
        out = self.render(note.cards()[0], note, {0: rewritten})
        self.assertIn(r'<span class="cloze" data-ordinal="1">\frac{a}{b</span>} is the slope.', out.answer_text)


if __name__ == "__main__":
    unittest.main()
