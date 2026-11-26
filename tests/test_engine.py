import json
import os
import random
import tempfile
import threading
import unittest

from cloze_rephraser import cloze
from cloze_rephraser.cache import Alternate, Cache, choose, needs_more
from cloze_rephraser.engine import Engine, generate
from cloze_rephraser.openrouter import ApiError, OpenRouterClient
from cloze_rephraser.secrets import SecretStore, mask

SRC = "{{c1::Insulin::hormone}} is secreted by the {{c2::beta cells}} of the pancreas."
GOOD = "In the pancreas, the [[2:beta cells]] release [[1:Insulin]]."
GOOD2 = "Release of [[1:Insulin]] is the job of the pancreatic [[2:beta cells]]."


def scripted(*outputs):
    calls = []

    def chat(messages, max_tokens):
        calls.append(messages)
        out = outputs[min(len(calls), len(outputs)) - 1]
        if isinstance(out, Exception):
            raise out
        return out

    chat.calls = calls
    return chat


class GenerateTests(unittest.TestCase):
    def test_ok(self):
        chat = scripted(GOOD)
        r = generate(SRC, chat)
        self.assertTrue(r.ok)
        self.assertEqual(r.attempts, 1)
        self.assertEqual(cloze.cloze_signature(r.text), cloze.cloze_signature(SRC))
        self.assertIn("[[1:Insulin]]", chat.calls[0][-1]["content"])

    def test_retry_after_invalid_output(self):
        chat = scripted("The pancreas releases [[1:Insulin]].", GOOD)
        r = generate(SRC, chat)
        self.assertTrue(r.ok)
        self.assertEqual(r.attempts, 2)
        self.assertIn("missing", chat.calls[1][-1]["content"])

    def test_gives_up(self):
        r = generate(SRC, scripted("nonsense"), max_attempts=2)
        self.assertFalse(r.ok)
        self.assertEqual((r.kind, r.attempts), ("invalid", 2))

    def test_api_error_is_not_retried(self):
        chat = scripted(ApiError("timeout", "slow"))
        r = generate(SRC, chat)
        self.assertEqual((r.kind, r.api_kind, len(chat.calls)), ("api", "timeout", 1))

    def test_unsupported_makes_no_call(self):
        chat = scripted(GOOD)
        r = generate("{{c1::chien}}: dog", chat)
        self.assertEqual((r.kind, len(chat.calls)), ("unsupported", 0))

    def test_avoids_earlier_alternates(self):
        earlier = cloze.restore(cloze.build_template(SRC), GOOD)
        chat = scripted(GOOD, GOOD2)
        r = generate(SRC, chat, avoid=[earlier])
        self.assertTrue(r.ok)
        self.assertNotEqual(r.text, earlier)
        self.assertIn("already seen", chat.calls[0][-1]["content"])
        # The model is always given the base text, never an alternate, to rewrite.
        self.assertTrue(chat.calls[0][-1]["content"].startswith("[[1:Insulin]] is secreted"))


    def test_prompt_lists_every_stored_alternate(self):
        template = cloze.build_template(SRC)
        stored = [cloze.restore(template, GOOD), cloze.restore(template, GOOD2)]
        third = "From the pancreas comes [[1:Insulin]], made by its [[2:beta cells]]."
        chat = scripted(third)
        r = generate(SRC, chat, avoid=stored)
        self.assertTrue(r.ok)
        prompt_text = chat.calls[0][-1]["content"]
        self.assertIn("- In the pancreas, the beta cells release Insulin.", prompt_text)
        self.assertIn("- Release of Insulin is the job of the pancreatic beta cells.", prompt_text)

    def test_near_duplicate_of_stored_alternate_is_rejected(self):
        stored = [cloze.restore(cloze.build_template(SRC), GOOD)]
        same_but_for_case_and_punctuation = "in the pancreas the [[2:beta cells]] release [[1:Insulin]]"
        r = generate(SRC, scripted(same_but_for_case_and_punctuation), avoid=stored, max_attempts=2)
        self.assertFalse(r.ok)
        self.assertIn("already stored", r.reason)


    def test_check_rejects_then_accepts(self):
        check = scripted("BAD: wrong word form", "OK")
        chat = scripted(GOOD, GOOD2)
        r = generate(SRC, chat, check=check, max_attempts=3)
        self.assertTrue(r.ok)
        self.assertEqual(r.attempts, 2)
        # The checker saw plain sentences with the answers filled in, not tokens or markup.
        seen = check.calls[0][-1]["content"]
        self.assertIn("Original:\nInsulin is secreted by the beta cells of the pancreas.", seen)
        self.assertIn("Reworded:\nIn the pancreas, the beta cells release Insulin.", seen)
        self.assertIn("wrong word form", chat.calls[1][-1]["content"])

    def test_check_that_never_accepts_means_no_alternate(self):
        r = generate(SRC, scripted(GOOD), check=scripted("BAD meaning reversed"), max_attempts=2)
        self.assertFalse(r.ok)
        self.assertEqual(r.kind, "invalid")
        self.assertIn("meaning reversed", r.reason)


MATH = "With n = 16 items and p = 4 processes, each gets {{c1::4}} items; process 2 starts at item {{c2::8::index}}."
MATH_NEW = "math-problem: true\nWith n = 24 items and p = 3 processes, each gets [[1:8]] items; process 2 starts at item [[2:16]]."
WORKING_OK = "24 / 3 = 8, 2 * 8 = 16.\n\nVERDICT: OK"


class MathTests(unittest.TestCase):
    def test_new_numbers_accepted_after_the_number_check(self):
        math_check = scripted(WORKING_OK)
        check = scripted("BAD should not be asked")
        r = generate(MATH, scripted(MATH_NEW), check=check, math_check=math_check)
        self.assertTrue(r.ok and r.math)
        self.assertEqual(
            r.text,
            "With n = 24 items and p = 3 processes, each gets {{c1::8}} items; process 2 starts at item {{c2::16::index}}.",
        )
        self.assertEqual(len(check.calls), 0)  # the meaning check does not apply: the facts changed
        seen = math_check.calls[0][-1]["content"]
        self.assertIn("each gets 4 items", seen)
        self.assertIn("each gets 8 items", seen)

    def test_wrong_arithmetic_is_rejected_by_the_number_check(self):
        math_check = scripted("24 / 3 = 8, not 6.\nVERDICT: BAD each gets 8, not 6")
        r = generate(MATH, scripted(MATH_NEW), math_check=math_check, max_attempts=2)
        self.assertFalse(r.ok)
        self.assertIn("each gets 8, not 6", r.reason)

    def test_no_verdict_counts_as_rejected(self):
        r = generate(MATH, scripted(MATH_NEW), math_check=scripted("looks fine to me"), max_attempts=1)
        self.assertFalse(r.ok)

    def test_flag_is_ignored_when_new_numbers_are_switched_off(self):
        r = generate(MATH, scripted(MATH_NEW), max_attempts=1)
        self.assertFalse(r.ok)
        self.assertIn("was edited", r.reason)

    def test_without_the_flag_tokens_stay_locked(self):
        out = "math-problem: false\nWith n = 24 items and p = 3 processes, each gets [[1:8]] items; process 2 starts at item [[2:16]]."
        r = generate(MATH, scripted(out), math_check=scripted(WORKING_OK), max_attempts=1)
        self.assertFalse(r.ok)
        self.assertIn("was edited", r.reason)

    def test_plain_rewording_still_works_with_the_flag_line(self):
        out = "math-problem: false\nEach of the p = 4 processes gets [[1:4]] of the n = 16 items, so process 2 starts at item [[2:8]]."
        check = scripted("OK")
        r = generate(MATH, scripted(out), check=check, math_check=scripted("VERDICT: BAD not asked"))
        self.assertTrue(r.ok)
        self.assertFalse(r.math)
        self.assertEqual(cloze.cloze_signature(r.text), cloze.cloze_signature(MATH))

    def test_only_numbers_may_change_inside_a_token(self):
        template = cloze.build_template(SRC)
        with self.assertRaises(cloze.ValidationError):
            cloze.restore(template, "In the pancreas, the [[2:alpha cells]] release [[1:Insulin]].", vary_numbers=True)
        template = cloze.build_template(MATH)
        with self.assertRaises(cloze.ValidationError) as cm:
            cloze.restore(template, "With n = 24 items and p = 3 processes, each gets [[1:eight]] items; process 2 starts at item [[2:16]].", vary_numbers=True)
        self.assertIn("only the numbers", str(cm.exception))

    def test_numbers_must_stay_of_the_same_kind(self):
        template = cloze.build_template(MATH)
        for out, why in (
            ("With n = 18 items and p = 4 processes, each gets [[1:4.5]] items; process 2 starts at item [[2:9]].", "decimal"),
            ("With n = 16000 items and p = 4 processes, each gets [[1:4000]] items; process 2 starts at item [[2:8000]].", "larger"),
            ("With n = 16 items and p = 4 processes, each gets [[1:4]] items; process 2 starts at item [[2:8]] exactly.", "no number was changed"),
        ):
            with self.assertRaises(cloze.ValidationError) as cm:
                cloze.restore(template, out, vary_numbers=True)
            self.assertIn(why, str(cm.exception))

    def test_numbers_in_mathjax_and_braces_are_mapped_back(self):
        src = r"A \(5 \times 5\) kernel on a \(100 \times 100\) image gives {{c1::\(96 \times 96\)}} and a ratio of {{c2::\frac{96}{100}}}."
        template = cloze.build_template(src)
        ids = {v: i + 1 for i, v in enumerate(template.visibles)}
        out = (
            f"A [[{ids[r'\(5 \times 5\)']}:\\(7 \\times 7\\)]] kernel on a "
            f"[[{ids[r'\(100 \times 100\)']}:\\(120 \\times 120\\)]] image gives "
            f"[[{ids[r'\(96 \times 96\)']}:\\(114 \\times 114\\)]] and a ratio of "
            f"[[{ids[r'\frac{96}{100}']}:\\frac{{114}}{{120}}]]."
        )
        self.assertEqual(
            cloze.restore(template, out, vary_numbers=True),
            r"A \(7 \times 7\) kernel on a \(120 \times 120\) image gives {{c1::\(114 \times 114\)}} and a ratio of {{c2::\frac{114}{120}}}.",
        )

    def test_fact_cards_cannot_be_given_new_numbers(self):
        template = cloze.build_template("The {{c1::French Revolution}} began with the storming of the Bastille in Paris.")
        with self.assertRaises(cloze.ValidationError) as cm:
            cloze.restore(template, "The storming of the Bastille in Paris began the [[1:French Revolution]].", vary_numbers=True)
        self.assertIn("not a calculation", str(cm.exception))

    def test_typed_answer_cards_would_skip_new_number_alternates(self):
        new = "With n = 24 items and p = 3 processes, each gets {{c1::8}} items; process 2 starts at item {{c2::16::index}}."
        self.assertFalse(cloze.same_ordinal_order(MATH, new))


class EngineTests(unittest.TestCase):
    def run_jobs(self, engine, jobs):
        done = threading.Event()
        results = {}

        def on_done(key, result):
            results[key] = result
            if len(results) == len(jobs):
                done.set()

        for key, chat in jobs:
            self.assertTrue(engine.submit(key, SRC, chat, on_done))
        self.assertTrue(done.wait(5))
        return results

    def test_success_and_dedupe(self):
        engine = Engine(lambda fn: fn())
        gate = threading.Event()

        def slow(messages, max_tokens):
            gate.wait(5)
            return GOOD

        done = threading.Event()
        out = {}
        self.assertTrue(engine.submit("k", SRC, slow, lambda k, r: (out.update(r=r), done.set())))
        self.assertFalse(engine.submit("k", SRC, slow, lambda k, r: None))  # already in flight
        gate.set()
        self.assertTrue(done.wait(5))
        self.assertTrue(out["r"].ok)
        engine.shutdown()

    def test_failure_backs_off_and_auth_pauses_everything(self):
        engine = Engine(lambda fn: fn())
        results = self.run_jobs(engine, [("a", scripted(ApiError("auth", "bad key")))])
        self.assertEqual(results["a"].kind, "api")
        self.assertFalse(engine.can_submit("a"))
        self.assertFalse(engine.can_submit("other"))  # paused after an auth error
        engine.reset()
        self.assertTrue(engine.can_submit("a"))
        engine.shutdown()

    def test_worker_survives_exceptions(self):
        engine = Engine(lambda fn: fn(), workers=1)

        def boom(messages, max_tokens):
            raise RuntimeError("x")

        results = self.run_jobs(engine, [("a", boom)])
        self.assertEqual(results["a"].kind, "error")
        results = self.run_jobs(engine, [("b", scripted(GOOD))])
        self.assertTrue(results["b"].ok)
        engine.shutdown()


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Cache(os.path.join(self.dir.name, "c.sqlite3"))

    def tearDown(self):
        self.cache.close()
        self.dir.cleanup()

    def test_fill_to_cap_then_stop(self):
        for i in range(5):
            self.cache.add(1, 0, "h", f"alt {i}", max_alternates=3)
        alts = self.cache.alternates(1, 0, "h")
        self.assertEqual([a.text for a in alts], ["alt 0", "alt 1", "alt 2"])
        self.assertFalse(needs_more(alts, 3))

    def test_no_duplicates(self):
        self.assertTrue(self.cache.add(1, 0, "h", "same", 5))
        self.assertFalse(self.cache.add(1, 0, "h", "same", 5))
        self.assertEqual(self.cache.count(), 1)

    def test_edited_note_drops_old_alternates(self):
        self.cache.add(1, 0, "old", "alt", 5)
        self.assertEqual(self.cache.alternates(1, 0, "new"), [])
        self.cache.add(1, 0, "new", "alt2", 5)
        self.assertEqual(self.cache.count(), 1)

    def test_launch_check_deletes_alternates_of_deleted_notes(self):
        self.cache.owner = "me"
        self.cache.add(1, 0, "h", "kept", 5)
        self.cache.add(2, 0, "h", "gone a", 5)
        self.cache.add(2, 1, "h", "gone b", 5)
        self.assertEqual(self.cache.prune(lambda nids: [n for n in nids if n == 1]), 2)
        self.assertEqual(self.cache.alternates(1, 0, "h")[0].text, "kept")
        self.assertEqual(self.cache.count(), 1)

    def test_launch_check_leaves_other_profiles_alone(self):
        self.cache.owner = "other"
        self.cache.add(7, 0, "h", "theirs", 5)
        self.cache._db.execute(
            "INSERT INTO alternates (nid, ord, src_hash, text, created) VALUES (8, 0, 'h', 'old store', 0)"
        )
        self.cache.owner = "me"
        # Neither note is in my collection: one is another profile's, one predates owners.
        self.assertEqual(self.cache.prune(lambda nids: []), 0)
        self.assertEqual(self.cache.count(), 2)
        # The old row's note turns up in my collection: it becomes mine, and goes when the note does.
        self.assertEqual(self.cache.prune(lambda nids: [8]), 0)
        self.assertEqual(self.cache.prune(lambda nids: []), 1)
        self.assertEqual(self.cache.count(), 1)

    def test_old_store_is_upgraded(self):
        path = os.path.join(self.dir.name, "old.sqlite3")
        import sqlite3
        db = sqlite3.connect(path)
        db.execute(
            "CREATE TABLE alternates (id INTEGER PRIMARY KEY AUTOINCREMENT, nid INTEGER NOT NULL,"
            " ord INTEGER NOT NULL, src_hash TEXT NOT NULL, text TEXT NOT NULL,"
            " shown INTEGER NOT NULL DEFAULT 0, last INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL)"
        )
        db.execute("INSERT INTO alternates (nid, ord, src_hash, text, created) VALUES (1, 0, 'h', 'A', 0)")
        db.commit()
        db.close()
        cache = Cache(path, owner="me")
        self.assertEqual(cache.alternates(1, 0, "h")[0].text, "A")
        self.assertTrue(cache.add(1, 0, "h", "B", 5))
        cache.close()

    def test_review_cycle(self):
        # One unseen alternate is kept in hand; a new one is wanted only
        # after it has been reviewed, until the cap is reached.
        self.assertTrue(needs_more(self.cache.alternates(1, 0, "h"), 2))
        self.cache.add(1, 0, "h", "A", 2)
        alts = self.cache.alternates(1, 0, "h")
        self.assertFalse(needs_more(alts, 2))
        self.assertEqual(choose(alts).text, "A")
        # While A is on screen its successor is already wanted.
        self.assertTrue(needs_more(alts, 2, on_screen="A"))
        self.cache.mark_shown(1, 0, "h", "A")
        alts = self.cache.alternates(1, 0, "h")
        self.assertTrue(needs_more(alts, 2))
        self.assertEqual(choose(alts).text, "A")  # nothing new yet: repeat rather than the base
        self.cache.add(1, 0, "h", "B", 2)
        self.assertEqual(choose(self.cache.alternates(1, 0, "h")).text, "B")  # unseen first
        self.cache.mark_shown(1, 0, "h", "B")
        alts = self.cache.alternates(1, 0, "h")
        self.assertFalse(needs_more(alts, 2))  # full: no more generation
        self.assertEqual(choose(alts).text, "A")  # random, but never the one just shown

    def test_random_choice_covers_the_list(self):
        alts = [Alternate("A", 1, False), Alternate("B", 2, True), Alternate("C", 1, False)]
        rng = random.Random(1)
        picks = {choose(alts, rng).text for _ in range(50)}
        self.assertEqual(picks, {"A", "C"})
        self.assertIsNone(choose([]))
        self.assertEqual(choose([Alternate("A", 3, True)]).text, "A")


class ClientTests(unittest.TestCase):
    def client(self, responses):
        self.requests = []

        def transport(method, url, headers, body, timeout):
            self.requests.append((method, url, headers, json.loads(body) if body else None))
            return responses[min(len(self.requests), len(responses)) - 1]

        return OpenRouterClient("sk-test", transport=transport, retry_wait=0)

    @staticmethod
    def ok(content):
        return (200, json.dumps({"choices": [{"message": {"content": content}}]}), {})

    def test_request_shape(self):
        c = self.client([self.ok("hi")])
        self.assertEqual(c.chat("~deepseek/deepseek-flash-latest", [{"role": "user", "content": "x"}]), "hi")
        method, url, headers, body = self.requests[0]
        self.assertEqual((method, url), ("POST", "https://openrouter.ai/api/v1/chat/completions"))
        self.assertEqual(headers["Authorization"], "Bearer sk-test")
        self.assertEqual(body["model"], "~deepseek/deepseek-flash-latest")
        self.assertEqual(body["reasoning"], {"effort": "none", "exclude": True})
        self.assertFalse(body["stream"])

    def test_errors(self):
        for status, kind in ((401, "auth"), (402, "credits"), (404, "model"), (400, "bad_request")):
            c = self.client([(status, json.dumps({"error": {"message": "nope"}}), {})])
            with self.assertRaises(ApiError) as cm:
                c.chat("m", [])
            self.assertEqual(cm.exception.kind, kind)
            self.assertEqual(len(self.requests), 1)

    def test_retry_once_on_429_and_5xx(self):
        c = self.client([(429, "{}", {}), self.ok("fine")])
        self.assertEqual(c.chat("m", []), "fine")
        c = self.client([(503, "{}", {})])
        with self.assertRaises(ApiError):
            c.chat("m", [])
        self.assertEqual(len(self.requests), 2)

    def test_empty_and_embedded_error(self):
        with self.assertRaises(ApiError) as cm:
            self.client([self.ok("  ")]).chat("m", [])
        self.assertEqual(cm.exception.kind, "empty")
        with self.assertRaises(ApiError) as cm:
            self.client([(200, json.dumps({"error": {"code": 402, "message": "x"}}), {})]).chat("m", [])
        self.assertEqual(cm.exception.kind, "credits")


class SecretTests(unittest.TestCase):
    def test_file_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            store = SecretStore(d, use_keyring=False)
            self.assertIsNone(store.get())
            store.set("  sk-or-v1-abcd1234\n")
            self.assertEqual(SecretStore(d, use_keyring=False).get(), "sk-or-v1-abcd1234")
            store.remove()
            self.assertFalse(os.path.exists(os.path.join(d, "secret.json")))
            self.assertIsNone(SecretStore(d, use_keyring=False).get())

    def test_mask(self):
        self.assertEqual(mask("sk-or-v1-abcd1234"), "sk-or-…1234")
        self.assertEqual(mask(""), "")


if __name__ == "__main__":
    unittest.main()
