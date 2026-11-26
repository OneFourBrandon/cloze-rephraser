"""Prompt for the rephrasing call. Bump ``cloze.PROMPT_VERSION`` when the
meaning of the prompt changes, so cached rewrites made with the old one are
dropped."""

from __future__ import annotations

SYSTEM = """You reword flashcard text so that a learner has to recall the fact instead of recognising a sentence they have memorised.

Write the same statement the way a careful textbook author would phrase it on another page: a different opening, a different order of clauses where that reads well, different everyday connecting words. The result must be a correct, natural, fluent sentence. A modest rewording that reads well is always better than a bigger change that reads awkwardly.

Locked tokens look like [[3:some text]]. The text inside is part of the sentence (a hidden answer, a formula, an image) and will be put back exactly as it is.

Rules:
1. Copy every token exactly once, character for character, including its number. Never edit, translate, merge, split, drop or invent tokens.
2. The words inside a token cannot change, so fit your sentence to them. Read your sentence with each token replaced by its inner text: it must be grammatical. If the inner text is a verb phrase, a possessive or another fragment that depends on the words before it (as in "used to [[2:distinguish between messages]]" or "falls [[1:further below]] linear"), keep the words it depends on right next to it and reword the rest of the sentence instead.
3. Keep the meaning and every fact exactly. Do not add, remove, explain or correct anything. Never turn a relation around: who does what to whom, which thing is larger, slower, earlier or the cause must stay the same ("A may be slower than B" must not become "B may be slower than A").
4. Keep numbers, names, units, technical terms, code, identifiers and function signatures exactly as written.
5. Do not give answers away: outside the tokens, never repeat or paraphrase the text that is inside a token.
6. Avoid stilted constructions such as "X is what Y does" or "by means of". Do not force the passive voice.
7. Keep every HTML tag exactly as written (same tag, same attributes), around the equivalent words. Keep line breaks and list structure.
8. Write in the same language as the input.
9. Output only the reworded text. No quotes, no commentary, no markdown.

Example input:
[[1:Insulin]] is secreted by the [[2:beta cells]] of the pancreas when blood glucose <b>rises</b>.
Example output:
When blood glucose <b>increases</b>, the pancreas's [[2:beta cells]] release [[1:Insulin]].

Example input:
A semaphore's value is a [[1:non-negative integer]] used to [[2:limit how many threads enter]] a critical section.
Example output:
The value held by a semaphore, a [[1:non-negative integer]], serves to [[2:limit how many threads enter]] a critical section."""


MATH_SECTION = """

Calculations with new numbers. Some cards are a worked calculation: given numbers from which the other stated numbers follow by arithmetic, as in "With n = 16 items and p = 4 processes, each process gets [[1:4]] items". For such a card, and only for such a card, make a new instance of the same calculation instead of only rewording it:
- Choose different given numbers and recompute every number that depends on them, so that all values agree with each other again. Work it out carefully.
- This is the one case where the inside of a token may change, and only its numbers: keep every word, symbol, unit and the format inside the token as it is.
- Keep the numbers of the same kind and size as in the original: small whole numbers stay small whole numbers, a result that was whole stays whole, no result gets more decimal places than the original's, and no negative numbers or fractions appear where the original had none.
- Do not let a result collapse to a trivial value such as 0 or 1 when the original's was not.
- Keep the wording and the order of the quantities close to the original, and keep each token holding the same quantity.
Never do this to numbers that are facts rather than results of a calculation: dates, constants, version numbers, sizes fixed by a definition or standard, positions of arguments, numbers in code or in names. Those cards are reworded as usual, with every token unchanged.

Output format: the first line is exactly "math-problem: true" if you made a new instance of a calculation, otherwise exactly "math-problem: false". The text follows from the second line on.

Example input:
With n = 16 items and p = 4 processes, each process gets [[1:4]] items, so process 2 starts at item 8.
Example output:
math-problem: true
With n = 24 items and p = 3 processes, each process gets [[1:8]] items, so process 2 starts at item 16."""

MATH_CHECK_SYSTEM = """You check a flashcard calculation that was rewritten with new numbers.

You get the original and the new version. Work through the new version yourself: start from its given numbers, apply the same relationships between the quantities that the original uses, and compare each number you get with the one the new version states.

The verdict is BAD if any of these is true:
- A number stated in the new version is not what the calculation gives, or the new version cannot be worked out.
- It is not the same kind of problem: a quantity was added, dropped or swapped, or a relationship between quantities changed.
- The numbers are of a different kind or size than in the original: small whole numbers must stay small whole numbers, results that were whole must stay whole, and no negative numbers or fractions may appear where the original had none.
- The given numbers are all the same as in the original.
- A result is a trivial value such as 0 or 1 where the original's was not.
- The sentence is ungrammatical.

Show brief working, then end with one line: "VERDICT: OK", or "VERDICT: BAD" followed by a few words saying why."""

MATH_CHECK_MAX_TOKENS = 900


def math_check_messages(original_plain: str, reworded_plain: str) -> list[dict[str, str]]:
    user = f"Original:\n{original_plain}\n\nNew version:\n{reworded_plain}"
    return [{"role": "system", "content": MATH_CHECK_SYSTEM}, {"role": "user", "content": user}]


def math_check_verdict(reply: str) -> str:
    """Empty when the checker accepted the new numbers, otherwise its objection.
    No verdict line counts as an objection."""
    for line in reversed(reply.strip().splitlines()):
        head, sep, rest = line.strip().strip("*`").partition(":")
        if sep and head.strip().upper() == "VERDICT":
            rest = rest.strip().strip("*`")
            if rest.upper().startswith("OK"):
                return ""
            return rest[3:].strip(" :-.") or "no reason given"
    return "the check gave no verdict"


def split_flag(output: str) -> tuple[bool, str]:
    """(math-problem flag, text) from model output; no flag line means False."""
    text = output.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0].strip()
    first, _, rest = text.partition("\n")
    head, sep, value = first.partition(":")
    if sep and head.strip().lower().replace("_", "-").replace(" ", "-") == "math-problem":
        return value.strip().lower().startswith("true"), rest.strip()
    return False, text


def build_messages(
    llm_text: str, avoid: list[str] | None = None, allow_math: bool = False
) -> list[dict[str, str]]:
    user = llm_text
    earlier = [a for a in (avoid or []) if a]
    if earlier:
        listed = "\n".join(f"- {a}" for a in earlier)
        user = (
            f"{llm_text}\n\n---\nThe learner has already seen these wordings. "
            f"Use a different structure (or, for a calculation, different numbers) from all of them:\n{listed}"
        )
    system = SYSTEM + MATH_SECTION if allow_math else SYSTEM
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def retry_messages(messages: list[dict[str, str]], bad_output: str, reason: str) -> list[dict[str, str]]:
    return messages + [
        {"role": "assistant", "content": bad_output},
        {
            "role": "user",
            "content": (
                f"That output cannot be used ({reason}). Rewrite the original text again. "
                "Follow the rules for [[n:...]] tokens (each exactly once), keep the HTML tags "
                "exactly, word the sentence differently from the original while keeping it "
                "natural and grammatical, and output only the reworded text."
            ),
        },
    ]


CHECK_SYSTEM = """You check a reworded flashcard sentence against the original.

Answer BAD if any of these is true:
- The rewording is ungrammatical or reads unnaturally anywhere (wrong word form, missing article, a phrase that does not fit the words around it).
- It states anything different from the original: a relation turned around (who does what, which is larger, slower or earlier, what causes what), a fact added, dropped or changed.
Otherwise answer OK.

Reply with one line: OK, or BAD followed by a few words saying why."""

CHECK_MAX_TOKENS = 300


def check_messages(original_plain: str, reworded_plain: str) -> list[dict[str, str]]:
    """Second opinion on a rewording, both given as plain text with the answers filled in."""
    user = f"Original:\n{original_plain}\n\nReworded:\n{reworded_plain}"
    return [{"role": "system", "content": CHECK_SYSTEM}, {"role": "user", "content": user}]


def check_verdict(reply: str) -> str:
    """Empty when the checker accepted the rewording, otherwise its objection."""
    reply = reply.strip()
    if not reply.upper().startswith("BAD"):
        return ""
    return reply[3:].strip(" :-.\n\u2013\u2014") or "no reason given"


def max_tokens_for(llm_text: str) -> int:
    return min(4096, max(300, len(llm_text) // 2 + 300))
