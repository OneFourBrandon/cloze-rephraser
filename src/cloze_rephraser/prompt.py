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


def build_messages(llm_text: str, avoid: list[str] | None = None) -> list[dict[str, str]]:
    user = llm_text
    earlier = [a for a in (avoid or []) if a]
    if earlier:
        listed = "\n".join(f"- {a}" for a in earlier)
        user = (
            f"{llm_text}\n\n---\nThe learner has already seen these wordings. "
            f"Use a different structure from all of them:\n{listed}"
        )
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def retry_messages(messages: list[dict[str, str]], bad_output: str, reason: str) -> list[dict[str, str]]:
    return messages + [
        {"role": "assistant", "content": bad_output},
        {
            "role": "user",
            "content": (
                f"That output cannot be used ({reason}). Rewrite the original text again. "
                "Copy every [[n:...]] token exactly once and unchanged, keep the HTML tags "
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
