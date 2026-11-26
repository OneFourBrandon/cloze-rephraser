"""Try the real model on sample cloze fields, outside Anki.

    set OPENROUTER_API_KEY=sk-or-...
    python tools/try_model.py [--model ID] [--rounds 3] [--key-file PATH]

For each sample it generates alternates the way the add-on does (always from
the base text, listing earlier alternates as wording to avoid) and prints
them, or the reason the output was rejected. The key is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from cloze_rephraser import cloze  # noqa: E402
from cloze_rephraser.engine import generate  # noqa: E402
from cloze_rephraser.openrouter import DEFAULT_MODEL, ApiError, OpenRouterClient  # noqa: E402

SAMPLES = [
    "{{c1::Insulin::hormone}} is secreted by the {{c2::beta cells}} of the pancreas when blood glucose rises.",
    r"The derivative of \(x^2\) with respect to \(x\) is {{c1::\(2x\)}} by the <b>power rule</b>.",
    "The {{c1::mitochondrion, site of {{c2::ATP}} synthesis::organelle}} is surrounded by two membranes.",
    r"For a line through the origin, the slope equals {{c1::\frac{a}{b}}} when it passes through \((b, a)\).",
    "In {{c1::1789}}, the {{c2::French Revolution}} began with the storming of the {{c3::Bastille}}.",
    '<div>The <i>left ventricle</i> <img src="heart.png"> pumps oxygenated blood into the {{c1::aorta}}.</div><div>[sound:beat.mp3]</div>',
    "Die Hauptstadt von {{c1::Österreich}} ist {{c2::Wien}}, das an der {{c3::Donau}} liegt.",
    "TCP guarantees {{c1::ordered, reliable delivery}} by using {{c2::sequence numbers}} and {{c3::acknowledgements}}.",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--key-file")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--samples", help="text file with one cloze field per line, used instead of the built-in samples")
    parser.add_argument("--no-math", action="store_true", help="do not let calculation cards get new numbers")
    parser.add_argument("--no-check", action="store_true", help="skip the grammar and meaning check call")
    parser.add_argument("--reasoning", default="none", help="reasoning effort sent to the model")
    args = parser.parse_args()
    samples = SAMPLES
    if args.samples:
        samples = [line.strip() for line in open(args.samples, encoding="utf-8") if line.strip()]
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if args.key_file:
        raw = open(args.key_file, encoding="utf-8").read().strip()
        try:
            key = json.loads(raw)["openrouter_api_key"]
        except (ValueError, KeyError, TypeError):
            key = raw
    if not key:
        print("Set OPENROUTER_API_KEY or pass --key-file.")
        return 2
    client = OpenRouterClient(key)
    calls = {"n": 0}

    def chat(messages, max_tokens):
        calls["n"] += 1
        return client.chat(args.model, messages, max_tokens=max_tokens, reasoning_effort=args.reasoning)

    def check(messages, max_tokens):
        calls["n"] += 1
        return client.chat(args.model, messages, max_tokens=max_tokens, temperature=0.0, reasoning_effort=args.reasoning)

    try:
        client.key_info()
    except ApiError as e:
        print("Key check failed:", e.message)
        return 1
    print(f"model: {args.model}\n")
    ok = bad = 0
    times = []
    for sample in samples:
        print("BASE:", sample)
        alternates: list[str] = []
        for _ in range(args.rounds):
            start = time.monotonic()
            result = generate(
                sample, chat, avoid=alternates, max_attempts=args.attempts, check=None if args.no_check else check,
                math_check=None if args.no_math else check,
            )
            times.append(time.monotonic() - start)
            if result.ok:
                ok += 1
                alternates.append(result.text)
                assert result.math or cloze.cloze_signature(result.text) == cloze.cloze_signature(sample)
                kind = "NEW NUMBERS" if result.math else "alt"
                print(f"  {kind} ({result.attempts} call, {times[-1]:.1f}s): {result.text}")
            else:
                bad += 1
                print(f"  REJECTED after {result.attempts} call(s) [{result.kind}]: {result.reason}")
        print()
    times.sort()
    print(f"{ok} accepted, {bad} rejected, {calls['n']} API calls, median {times[len(times) // 2]:.1f}s, max {times[-1]:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
