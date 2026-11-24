import unittest

from cloze_rephraser import cloze
from cloze_rephraser.cloze import Unsupported, ValidationError


def sig(text):
    return [(c.ordinal, c.answer, c.hint) for c in cloze.all_clozes(text)]


class ParseTests(unittest.TestCase):
    def test_single(self):
        top, ok = cloze.parse_clozes("The capital of France is {{c1::Paris}}.")
        self.assertTrue(ok)
        self.assertEqual(len(top), 1)
        c = top[0]
        self.assertEqual((c.ordinal, c.answer, c.hint, c.raw), (1, "Paris", None, "{{c1::Paris}}"))

    def test_hint(self):
        self.assertEqual(sig("{{c1::Paris::city}} x"), [(1, "Paris", "city")])

    def test_hint_keeps_later_colons(self):
        # Anki splits at the first "::" only.
        self.assertEqual(sig("{{c1::a::h1::h2}}"), [(1, "a", "h1::h2")])

    def test_multiple_and_repeated_numbers(self):
        text = "{{c1::A}} binds {{c2::B}} and {{c1::C::third}}"
        self.assertEqual(sig(text), [(1, "A", None), (2, "B", None), (1, "C", "third")])

    def test_nested(self):
        top, ok = cloze.parse_clozes("{{c1::a {{c2::b {{c3::c}}}} d::hint}} tail")
        self.assertTrue(ok)
        self.assertEqual(len(top), 1)
        outer = top[0]
        self.assertEqual((outer.answer, outer.hint), ("a b c d", "hint"))
        self.assertEqual([(c.ordinal, c.answer) for c in outer.walk()], [(1, "a b c d"), (2, "b c"), (3, "c")])

    def test_mathjax_braces_close_at_first_double_brace(self):
        # Same as Anki: the cloze ends at the first "}}", one "}" is left over.
        top, ok = cloze.parse_clozes(r"{{c1::\frac{a}{b}}} x")
        self.assertTrue(ok)
        self.assertEqual(top[0].answer, r"\frac{a}{b")
        self.assertEqual(top[0].raw, r"{{c1::\frac{a}{b}}")

    def test_unclosed_is_malformed(self):
        _, ok = cloze.parse_clozes("{{c1::open and {{c2::closed}} tail")
        self.assertFalse(ok)

    def test_stray_close_is_text(self):
        top, ok = cloze.parse_clozes("{{c1::a}} }} stray")
        self.assertTrue(ok)
        self.assertEqual(len(top), 1)

    def test_not_clozes(self):
        for text in ("{{C1::upper}}", "{{c::x}}", "{{cx::y}}", "{c1::x}", "plain"):
            self.assertFalse(cloze.has_cloze(text), text)

    def test_empty_cloze(self):
        self.assertEqual(sig("{{c1::}} empty"), [(1, "", None)])

    def test_same_ordinal_order(self):
        a = "{{c1::A}} then {{c2::X}} then {{c1::B}}"
        self.assertTrue(cloze.same_ordinal_order(a, "{{c2::X}} after {{c1::A}} before {{c1::B}}"))
        self.assertFalse(cloze.same_ordinal_order(a, "{{c1::B}} then {{c2::X}} then {{c1::A}}"))

    def test_image_occlusion(self):
        self.assertTrue(cloze.is_image_occlusion("{{c1::image-occlusion:rect:left=.1:top=.2}}"))
        self.assertFalse(cloze.is_image_occlusion("{{c1::an image}}"))


class TemplateTests(unittest.TestCase):
    def test_tokens_and_visible_text(self):
        t = cloze.build_template("{{c1::Insulin::hormone}} is made by {{c2::beta cells}}.")
        self.assertEqual(t.llm_text, "[[1:Insulin]] is made by [[2:beta cells]].")
        self.assertEqual(t.atoms, ["{{c1::Insulin::hormone}}", "{{c2::beta cells}}"])

    def test_nested_cloze_is_one_token(self):
        t = cloze.build_template("Before {{c1::a {{c2::b}} c}} after")
        self.assertEqual(t.llm_text, "Before [[1:a b c]] after")
        self.assertEqual(t.atoms, ["{{c1::a {{c2::b}} c}}"])

    def test_leftover_mathjax_brace_stays_with_cloze(self):
        t = cloze.build_template(r"The ratio is {{c1::\frac{a}{b}}} here")
        self.assertEqual(t.atoms, [r"{{c1::\frac{a}{b}}}"])
        self.assertEqual(t.llm_text, r"The ratio is [[1:\frac{a}{b}]] here")

    def test_cloze_inside_mathjax_is_one_token(self):
        t = cloze.build_template(r"We know \(x = {{c1::\frac{a}{b}}}\) holds and \[E=mc^2\] too")
        self.assertEqual(t.atoms, [r"\(x = {{c1::\frac{a}{b}}}\)", r"\[E=mc^2\]"])
        self.assertEqual(t.llm_text, r"We know [[1:\(x = \frac{a}{b}\)]] holds and [[2:\[E=mc^2\] ]] too")

    def test_media_and_plain_tags(self):
        t = cloze.build_template(
            '<b>Heart</b> <img src="h.png"> pumps {{c1::blood}} [sound:beat.mp3]<br>daily'
        )
        self.assertEqual(t.atoms, ['<img src="h.png">', "{{c1::blood}}", "[sound:beat.mp3]"])
        self.assertEqual(t.tags, ["<b>", "</b>", "<br>"])
        self.assertEqual(
            t.llm_text, "<b>Heart</b> [[1:(image)]] pumps [[2:blood]] [[3:(audio)]]<br>daily"
        )

    def test_tag_straddling_a_cloze_joins_it(self):
        t = cloze.build_template("x {{c1::<b>bold}}</b> y")
        self.assertEqual(t.atoms, ["{{c1::<b>bold}}"])
        self.assertEqual(t.tags, ["</b>"])

    def test_html_inside_cloze_is_hidden_from_model(self):
        t = cloze.build_template("It is {{c1::<i>E.&nbsp;coli</i>}} here")
        self.assertEqual(t.llm_text, "It is [[1:E. coli]] here")

    def test_table_is_one_token(self):
        t = cloze.build_template("See <table><tr><td>{{c1::x}}</td></tr></table> for the value")
        self.assertEqual(t.visibles, ["(table)"])

    def test_multi_ordinal_is_frozen(self):
        t = cloze.build_template("{{c1,2::both}} and {{c3::z}} are here")
        self.assertEqual(t.atoms, ["{{c1,2::both}}", "{{c3::z}}"])

    def test_double_brackets_in_answer_cannot_break_tokens(self):
        t = cloze.build_template("Matrix {{c1::a[[0]]}} is first")
        self.assertEqual(t.llm_text, "Matrix [[1:a[ [0] ] ]] is first")
        out = cloze.restore(t, "First comes matrix [[1:a[ [0] ] ]]")
        self.assertEqual(out, "First comes matrix {{c1::a[[0]]}}")

    def test_existing_token_like_text_is_unsupported(self):
        with self.assertRaises(Unsupported):
            cloze.build_template("see [[1: note]] and {{c1::x}}")


class AnalyzeTests(unittest.TestCase):
    def test_ok(self):
        cloze.analyze_field("The capital of France is {{c1::Paris}}.")

    def test_rejections(self):
        cases = {
            "no cloze here at all": "no cloze",
            "{{c1::chien}}: dog": "no sentence",
            "{{c1::image-occlusion:rect:left=.1}} some words around it": "image occlusion",
            "{{c1::open and never closed, with words": "malformed",
            "word " * 900 + "{{c1::x}}": "too long",
        }
        for text, reason in cases.items():
            with self.assertRaises(Unsupported) as cm:
                cloze.analyze_field(text)
            self.assertIn(reason, str(cm.exception))


class RestoreTests(unittest.TestCase):
    SRC = "{{c1::Insulin::hormone}} is secreted by the {{c2::beta cells}} of the pancreas."

    def setUp(self):
        self.t = cloze.build_template(self.SRC)

    def test_reordered(self):
        out = cloze.restore(self.t, "In the pancreas, the [[2:beta cells]] release [[1:Insulin]].")
        self.assertEqual(
            out, "In the pancreas, the {{c2::beta cells}} release {{c1::Insulin::hormone}}."
        )
        self.assertEqual(cloze.cloze_signature(out), cloze.cloze_signature(self.SRC))

    def test_case_change_in_token_restores_original_answer(self):
        out = cloze.restore(self.t, "[[2:Beta cells]] of the pancreas release [[1:insulin]].")
        self.assertIn("{{c2::beta cells}}", out)
        self.assertIn("{{c1::Insulin::hormone}}", out)

    def test_code_fence_removed(self):
        out = cloze.restore(self.t, "```\nThe pancreas's [[2:beta cells]] release [[1:Insulin]].\n```")
        self.assertTrue(out.startswith("The pancreas's"))

    def assertRejected(self, output, reason, template=None):
        with self.assertRaises(ValidationError) as cm:
            cloze.restore(template or self.t, output)
        self.assertIn(reason, str(cm.exception))

    def test_missing_token(self):
        self.assertRejected("The pancreas releases [[1:Insulin]].", "missing")

    def test_duplicate_token(self):
        self.assertRejected("[[1:Insulin]] and [[1:Insulin]] from [[2:beta cells]].", "more than once")

    def test_unknown_token(self):
        self.assertRejected("[[1:Insulin]] [[2:beta cells]] [[3:glucagon]] of the pancreas", "unknown")

    def test_edited_answer(self):
        self.assertRejected("The pancreas's [[2:alpha cells]] release [[1:Insulin]].", "edited")

    def test_cloze_syntax_written_by_model(self):
        self.assertRejected(
            "The pancreas's [[2:beta cells]] release [[1:Insulin]] and {{c3::glucagon}}.", "changed"
        )

    def test_answer_leak(self):
        self.assertRejected(
            "The hormone insulin, [[1:Insulin]], comes from pancreatic [[2:beta cells]].", "leaked"
        )

    def test_unchanged(self):
        self.assertRejected(
            "[[1:Insulin]] is secreted by the [[2:beta cells]] of the pancreas.", "unchanged"
        )

    def test_empty(self):
        self.assertRejected("   ", "empty")

    def test_commentary_too_long(self):
        self.assertRejected(
            "Here is the rewritten sentence you asked for, with a clearly different structure and "
            "all of the tokens copied exactly as instructed, I hope this is helpful for studying: "
            "the pancreas's [[2:beta cells]] release [[1:Insulin]]. Let me know if you would like "
            "another version or a different style of wording for this flashcard.",
            "length",
        )

    def test_html_tags(self):
        t = cloze.build_template("<b>Insulin</b> lowers {{c1::blood glucose}} <i>quickly</i>.<br>")
        ok = cloze.restore(t, "<i>Quickly</i>, [[1:blood glucose]] is lowered by <b>insulin</b>.<br>")
        self.assertIn("{{c1::blood glucose}}", ok)
        self.assertRejected("[[1:blood glucose]] is quickly lowered by insulin.", "tags", t)
        self.assertRejected("<i><b>Quickly</i></b> [[1:blood glucose]] falls from insulin.<br>", "nest", t)
        self.assertRejected(
            "<b>Insulin</b> makes [[1:blood glucose]] < before, <i>quickly</i>.<br>", "stray", t
        )

    def test_new_math_or_media_rejected(self):
        self.assertRejected(
            r"The pancreas's [[2:beta cells]] release [[1:Insulin]] \(x\).", "protected"
        )

    def test_mathjax_survives(self):
        src = r"The derivative of \(x^2\) is {{c1::\(2x\)}} by the power rule."
        t = cloze.build_template(src)
        out = cloze.restore(t, r"By the power rule, differentiating [[1:\(x^2\)]] gives [[2:\(2x\)]].")
        self.assertEqual(out, r"By the power rule, differentiating \(x^2\) gives {{c1::\(2x\)}}.")

    def test_frac_brace_survives(self):
        src = r"The slope equals {{c1::\frac{a}{b}}} for this line."
        t = cloze.build_template(src)
        out = cloze.restore(t, r"For this line, [[1:\frac{a}{b}]] is the slope.")
        self.assertEqual(out, r"For this line, {{c1::\frac{a}{b}}} is the slope.")

    def test_nested_survives(self):
        src = "The {{c1::mitochondrion, site of {{c2::ATP}} synthesis::organelle}} has two membranes."
        t = cloze.build_template(src)
        out = cloze.restore(t, "Two membranes surround the [[1:mitochondrion, site of ATP synthesis]].")
        self.assertEqual(cloze.cloze_signature(out), cloze.cloze_signature(src))
        self.assertIn("::organelle}}", out)


class HashTests(unittest.TestCase):
    def test_hash_tracks_text(self):
        self.assertEqual(cloze.source_hash("a"), cloze.source_hash("a"))
        self.assertNotEqual(cloze.source_hash("a"), cloze.source_hash("b"))


if __name__ == "__main__":
    unittest.main()
