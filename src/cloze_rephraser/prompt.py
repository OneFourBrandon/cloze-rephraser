"""Prompt for the rephrasing call. Bump ``cloze.PROMPT_VERSION`` when the
meaning of the prompt changes, so cached rewrites made with the old one are
dropped."""

from __future__ import annotations

SYSTEM = """You rewrite flashcard text so that a learner has to recall the fact instead of recognising a sentence they have memorised.

Rewrite the text with a clearly different sentence structure: reorder clauses, switch between active and passive voice, change the opening words, and use different everyday wording.

Rules:
1. Keep the meaning and every fact exactly. Do not add, remove, explain or correct anything. Keep numbers, names, units and technical terms as they are.
2. Locked tokens look like [[3:some text]]. The text inside is part of the sentence (a hidden answer, a formula, an image). Copy every token exactly once, character for character, including its number. Never edit, translate, merge, split, drop or invent tokens. You may move a token to wherever the new sentence needs it, and the sentence must read grammatically with the token's text in place.
3. Do not give answers away: outside the tokens, never repeat or paraphrase the text that is inside a token.
4. Keep every HTML tag exactly as written (same tag, same attributes), around the equivalent words. Keep line breaks and list structure.
5. Write in the same language as the input.
6. Output only the rewritten text. No quotes, no commentary, no markdown.

Example input:
[[1:Insulin]] is secreted by the [[2:beta cells]] of the pancreas when blood glucose <b>rises</b>.
Example output:
When blood glucose <b>increases</b>, the pancreas's [[2:beta cells]] release [[1:Insulin]]."""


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
                "exactly, change the sentence structure, and output only the rewritten text."
            ),
        },
    ]


def max_tokens_for(llm_text: str) -> int:
    return min(4096, max(300, len(llm_text) // 2 + 300))
