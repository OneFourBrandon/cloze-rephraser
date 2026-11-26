"""Cloze parsing, masking and validation. Pure Python, no Anki imports.

The pipeline for one note field:

1. ``build_template(field)`` finds every *protected span* and replaces it with
   a numbered token ``[[3:visible text]]``. Protected spans are top-level
   cloze deletions (with everything nested inside them), MathJax / LaTeX,
   sound tags, images and a few whole elements (tables, scripts, ...).
   Ordinary HTML tags stay in the text as they are.
2. The model rewrites the masked text.
3. ``restore(template, output)`` puts the original markup back token by token
   and re-analyses the result. Anything that does not have exactly the same
   protected spans, the same clozes and the same HTML tags is rejected.

Cloze parsing mirrors Anki's Rust tokenizer (rslib/src/cloze.rs): an opening
marker is ``{{c<digits>::``, the leftmost ``}}`` closes the innermost open
cloze, a ``}}`` with nothing open is plain text, and the hint is whatever
follows the first ``::`` in a run of text inside a cloze.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field

PROMPT_VERSION = "3"

_MARKER = re.compile(r"\{\{c(\d+)::|\}\}")
_HAS_CLOZE = re.compile(r"\{\{c\d+::")
TOKEN_RE = re.compile(r"\[\[(\d+):(.*?)\]\]", re.S)
_TOKEN_LIKE = re.compile(r"\[\[\d+:")

_FLAGS = re.S | re.I
# Spans the model must never touch. Order does not matter: overlaps are merged.
_ATOM_PATTERNS = [
    re.compile(r"\\\(.*?\\\)", _FLAGS),  # MathJax inline
    re.compile(r"\\\[.*?\\\]", _FLAGS),  # MathJax block
    re.compile(r"\[latex\].*?\[/latex\]", _FLAGS),
    re.compile(r"\[\$\$\].*?\[/\$\$\]", _FLAGS),
    re.compile(r"\[\$\].*?\[/\$\]", _FLAGS),
    re.compile(r"\[sound:[^\]]*\]", _FLAGS),
    re.compile(r"\[anki:[^\]]*\]", _FLAGS),
    re.compile(r"<!--.*?-->", _FLAGS),
    re.compile(
        r"<(script|style|svg|math|table|audio|video|object|iframe|pre|code|select|textarea)\b[^>]*>"
        r".*?</\1\s*>",
        _FLAGS,
    ),
    re.compile(r"<(?:img|input|embed|source|canvas)\b[^>]*>", _FLAGS),
    # Multi-ordinal clozes ({{c1,2::x}}) are not parsed by Anki 25.x, but
    # freeze them anyway so a future Anki that does parse them stays correct.
    re.compile(r"\{\{c\d+(?:,\d+)+::.*?\}\}", _FLAGS),
]
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_IMG = re.compile(r"<img\b[^>]*>", re.I)
_SOUND = re.compile(r"\[sound:[^\]]*\]", re.I)
_ELEMENT_START = re.compile(
    r"<(script|style|svg|math|table|audio|video|object|iframe|select|textarea)\b", re.I
)
_MATH_START = re.compile(r"\\\(|\\\[|\[latex\]|\[\$\$?\]", re.I)
_VOID = {
    "br", "hr", "wbr", "img", "input", "meta", "link", "col", "area", "base",
    "embed", "source", "track", "param",
}
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")
_WORD = re.compile(r"\w+")
_ENTITY_SPACE = re.compile(r"&nbsp;|&#160;|&#xa0;", re.I)


class ValidationError(Exception):
    """The model output cannot be used. ``str(e)`` is a short reason."""


class Unsupported(Exception):
    """The field has nothing we can or should rephrase."""


# --- cloze parsing ----------------------------------------------------------------


@dataclass
class Cloze:
    ordinal: int
    start: int
    end: int  # exclusive, just past the closing ``}}``
    raw: str
    answer: str  # hidden text, nested clozes resolved, hint removed
    hint: str | None
    children: list["Cloze"] = field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class _Frame:
    __slots__ = ("ordinal", "start", "parts", "hint", "children")

    def __init__(self, ordinal: int, start: int) -> None:
        self.ordinal = ordinal
        self.start = start
        self.parts: list[str] = []
        self.hint: str | None = None
        self.children: list[Cloze] = []

    def add_text(self, text: str) -> None:
        if not text:
            return
        head, sep, hint = text.partition("::")
        if sep:
            if head:
                self.parts.append(head)
            self.hint = hint
        else:
            self.parts.append(text)


def parse_clozes(text: str) -> tuple[list[Cloze], bool]:
    """Return ``(top_level_clozes, well_formed)``.

    ``well_formed`` is False when an opening marker is never closed; Anki
    drops such text, so callers leave those fields alone.
    """
    top: list[Cloze] = []
    stack: list[_Frame] = []
    pos = 0
    for m in _MARKER.finditer(text):
        if stack:
            stack[-1].add_text(text[pos:m.start()])
        pos = m.end()
        if m.group(1) is not None:
            stack.append(_Frame(int(m.group(1)), m.start()))
            continue
        if not stack:
            continue  # stray "}}" is plain text
        frame = stack.pop()
        cloze = Cloze(
            ordinal=frame.ordinal,
            start=frame.start,
            end=m.end(),
            raw=text[frame.start:m.end()],
            answer="".join(frame.parts),
            hint=frame.hint,
            children=frame.children,
        )
        if stack:
            stack[-1].parts.append(cloze.answer)
            stack[-1].children.append(cloze)
        else:
            top.append(cloze)
    return top, not stack


def has_cloze(text: str) -> bool:
    return bool(_HAS_CLOZE.search(text))


def all_clozes(text: str) -> list[Cloze]:
    top, _ = parse_clozes(text)
    return [c for t in top for c in t.walk()]


def cloze_signature(text: str) -> list[tuple[int, str, str | None]]:
    """Order-independent description of every cloze: number, hidden text, hint."""
    return sorted((c.ordinal, c.answer, c.hint) for c in all_clozes(text))


def same_ordinal_order(original: str, rewritten: str) -> bool:
    """True when clozes sharing a number keep their relative order.

    Matters only for ``{{type:cloze:...}}`` cards, where Anki compares the
    typed answer against the answers in note order.
    """

    def by_ordinal(text: str) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for c in sorted(all_clozes(text), key=lambda c: c.start):
            out.setdefault(c.ordinal, []).append(c.answer)
        return out

    return by_ordinal(original) == by_ordinal(rewritten)


def is_image_occlusion(text: str) -> bool:
    return any(c.answer.lstrip().startswith("image-occlusion:") for c in all_clozes(text))


# --- protected spans ------------------------------------------------------------------


def _cloze_spans(text: str, clozes: list[Cloze]) -> list[tuple[int, int]]:
    spans = []
    for c in clozes:
        end = c.end
        # "{{c1::\frac{a}{b}}}": Anki closes the cloze at the first "}}" and
        # leaves the last "}" outside. Keep those braces glued to the cloze.
        inner = text[c.start:c.end - 2]
        deficit = inner.count("{") - 2 - inner.count("}")
        while deficit > 0 and end < len(text) and text[end] == "}":
            end += 1
            deficit -= 1
        spans.append((c.start, end))
    return spans


def _merge(atoms: list[tuple[int, int]], tags: list[tuple[int, int]]) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Union overlapping atoms; a tag that overlaps an atom joins the atom."""
    while True:
        atoms.sort()
        merged: list[tuple[int, int]] = []
        for s, e in atoms:
            if merged and s < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        atoms = merged
        free_tags = []
        grew = False
        for ts, te in tags:
            hit = next((i for i, (s, e) in enumerate(atoms) if ts < e and s < te), None)
            if hit is None:
                free_tags.append((ts, te))
            else:
                s, e = atoms[hit]
                if ts < s or te > e:
                    atoms[hit] = (min(s, ts), max(e, te))
                    grew = True
        tags = free_tags
        if not grew:
            return atoms, tags


def _spans(text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[Cloze], bool]:
    clozes, ok = parse_clozes(text)
    atoms = _cloze_spans(text, clozes)
    for pattern in _ATOM_PATTERNS:
        atoms.extend(m.span() for m in pattern.finditer(text))
    tags = [m.span() for m in _TAG.finditer(text)]
    atoms, tags = _merge(atoms, tags)
    return atoms, tags, clozes, ok


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _norm(text: str) -> str:
    return _collapse(text).casefold()


def _visible(raw: str) -> str:
    """What the model sees inside a token. Never restored, so it may be lossy."""
    element = _ELEMENT_START.match(raw)
    if element:
        return f"({element.group(1).lower()})"
    if raw.startswith("<!--"):
        return "(comment)"
    clozes, _ = parse_clozes(raw)
    out, pos = [], 0
    for c in clozes:
        out.append(raw[pos:c.start])
        out.append(c.answer)
        pos = c.end
    out.append(raw[pos:])
    text = "".join(out)
    text = _IMG.sub(" (image) ", text)
    text = _SOUND.sub(" (audio) ", text)
    if not _MATH_START.search(text):
        text = _TAG.sub("", text)
    text = _ENTITY_SPACE.sub(" ", text)
    text = _collapse(text).replace("[[", "[ [").replace("]]", "] ]")
    if len(text) > 400:
        text = text[:400] + "…"
    if text.endswith("]"):
        text += " "  # keep the token's closing "]]" unambiguous
    return text or "…"


def plain_text(html_text: str) -> str:
    text = _TAG.sub(" ", html_text)
    return _collapse(_ENTITY_SPACE.sub(" ", text))


def _count_words(text: str) -> int:
    plain = plain_text(text)
    return len(_WORD.findall(plain)) + len(_CJK.findall(plain)) // 2


@dataclass
class Template:
    source: str
    llm_text: str  # what the model is asked to rewrite
    atoms: list[str]  # raw protected spans; token id = index + 1
    visibles: list[str]
    tags: list[str]  # ordinary HTML tags outside atoms, in order
    free_text: str  # text outside atoms (tags kept)
    cloze_atoms: list[int]  # indexes of atoms that contain a cloze

    @property
    def free_words(self) -> int:
        return _count_words(self.free_text)


def build_template(text: str) -> Template:
    atoms, tags, _clozes, ok = _spans(text)
    if not ok:
        raise Unsupported("unclosed cloze")
    parts, free, raws, visibles, cloze_atoms = [], [], [], [], []
    pos = 0
    for s, e in atoms:
        free.append(text[pos:s])
        parts.append(text[pos:s])
        raw = text[s:e]
        raws.append(raw)
        visibles.append(_visible(raw))
        if has_cloze(raw):
            cloze_atoms.append(len(raws) - 1)
        parts.append(f"[[{len(raws)}:{visibles[-1]}]]")
        pos = e
    free.append(text[pos:])
    parts.append(text[pos:])
    free_text = "\x00".join(free)
    if _TOKEN_LIKE.search(free_text):
        raise Unsupported("text already contains [[n: markers")
    return Template(
        source=text,
        llm_text="".join(parts),
        atoms=raws,
        visibles=visibles,
        tags=[text[s:e] for s, e in tags],
        free_text=free_text,
        cloze_atoms=cloze_atoms,
    )


def analyze_field(text: str, min_words: int = 3, max_chars: int = 3000) -> Template:
    """Template for a field worth rephrasing, else raise ``Unsupported``."""
    if not has_cloze(text):
        raise Unsupported("no cloze")
    if len(text) > max_chars:
        raise Unsupported("too long")
    clozes, ok = parse_clozes(text)
    if not ok or not clozes:
        raise Unsupported("malformed cloze")
    if is_image_occlusion(text):
        raise Unsupported("image occlusion")
    template = build_template(text)
    if template.free_words < min_words:
        raise Unsupported("no sentence around the cloze")
    return template


def same_wording(a: str, b: str) -> bool:
    """Two field texts read the same, ignoring case, spacing, punctuation and markup."""

    def key(text: str) -> str:
        try:
            text = TOKEN_RE.sub(lambda m: m.group(2), build_template(text).llm_text)
        except Unsupported:
            pass
        return " ".join(_WORD.findall(plain_text(text).casefold()))

    return key(a) == key(b)


def source_hash(text: str) -> str:
    return hashlib.sha1((PROMPT_VERSION + "\0" + text).encode("utf-8")).hexdigest()


def prompt_plain(text: str) -> str:
    """Readable one-line form of a field (answers shown) for 'avoid' examples."""
    try:
        template = build_template(text)
    except Unsupported:
        return ""
    return plain_text(TOKEN_RE.sub(lambda m: m.group(2), template.llm_text))


# --- validation ---------------------------------------------------------------------------


def _clean_output(output: str) -> str:
    out = output.strip()
    if out.startswith("```"):
        out = re.sub(r"^```[A-Za-z]*\s*\n?", "", out)
        out = re.sub(r"\n?```\s*$", "", out)
    return out.strip()


def _tag_name(tag: str) -> str:
    m = re.match(r"</?([A-Za-z][A-Za-z0-9-]*)", tag)
    return m.group(1).lower() if m else ""


def _balanced(tags: list[str]) -> bool:
    stack: list[str] = []
    for tag in tags:
        name = _tag_name(tag)
        if name in _VOID or tag.endswith("/>"):
            continue
        if tag.startswith("</"):
            if not stack or stack.pop() != name:
                return False
        else:
            stack.append(name)
    return not stack


def _stray_angles(free_text: str) -> int:
    rest = _TAG.sub("", free_text)
    return rest.count("<") + rest.count(">")


_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_CLOZE_OPEN = re.compile(r"\{\{c\d+::")


def numbers_in(text: str) -> list[str]:
    return _NUMBER.findall(text)


def _shape(text: str) -> str:
    """The text with every number blanked: what must stay fixed in a number problem."""
    return _NUMBER.sub("#", _norm(text))


def _renumber(raw: str, visible: str, edited: str) -> str | None:
    """``raw`` with its numbers replaced by those of ``edited``, or None when
    the edit touches anything but numbers, or the span is not plain enough to
    map the numbers back safely (nested deletions, markup, a hint with digits)."""
    if _shape(edited) != _shape(visible):
        return None
    opener = _CLOZE_OPEN.match(raw)
    start = opener.end() if opener else 0
    spots = list(_NUMBER.finditer(raw, start))
    if [m.group() for m in spots] != numbers_in(visible):
        return None
    new = numbers_in(edited)
    out, pos = [], 0
    for m, value in zip(spots, new):
        out.append(raw[pos:m.start()])
        out.append(value)
        pos = m.end()
    out.append(raw[pos:])
    return "".join(out)


def restore(template: Template, output: str, vary_numbers: bool = False) -> str:
    """Turn model output back into field text, or raise ``ValidationError``.

    ``vary_numbers`` is for a calculation rewritten with new numbers: numbers
    inside locked tokens may then differ, and nothing else inside them.
    """
    out = _clean_output(output)
    if not out:
        raise ValidationError("empty output")
    if vary_numbers and len(numbers_in(plain_text(prompt_plain(template.source)))) < 2:
        raise ValidationError("not a calculation: answer with math-problem: false and leave every token unchanged")
    seen: set[int] = set()
    replaced: dict[int, str] = {}
    for m in TOKEN_RE.finditer(out):
        idx = int(m.group(1))
        if idx < 1 or idx > len(template.atoms):
            raise ValidationError(f"unknown token {idx}")
        if idx in seen:
            raise ValidationError(f"token {idx} used more than once")
        if _norm(m.group(2)) != _norm(template.visibles[idx - 1]):
            if not vary_numbers:
                raise ValidationError(f"token {idx} was edited")
            raw = _renumber(template.atoms[idx - 1], template.visibles[idx - 1], m.group(2))
            if raw is None:
                raise ValidationError(f"token {idx}: only the numbers inside it may change")
            replaced[idx] = raw
        seen.add(idx)
    if len(seen) != len(template.atoms):
        missing = sorted(set(range(1, len(template.atoms) + 1)) - seen)
        raise ValidationError(f"missing token(s) {missing}")

    restored = TOKEN_RE.sub(
        lambda m: replaced.get(int(m.group(1)), template.atoms[int(m.group(1)) - 1]), out
    )
    try:
        again = build_template(restored)
    except Unsupported as e:
        raise ValidationError(f"broken markup: {e}") from None

    if vary_numbers:
        if Counter(map(_shape, again.atoms)) != Counter(map(_shape, template.atoms)):
            raise ValidationError("protected spans changed")
        shape = lambda text: sorted((c.ordinal, _shape(c.answer), c.hint) for c in all_clozes(text))  # noqa: E731
        if shape(restored) != shape(template.source):
            raise ValidationError("cloze deletions changed in more than their numbers")
        old, new = numbers_in(prompt_plain(template.source)), numbers_in(prompt_plain(restored))
        if sorted(old) == sorted(new):
            raise ValidationError("marked as a calculation but no number was changed")
        # Same kind of numbers as the note: no finer decimals, nothing far larger.
        places = lambda n: len(n.partition(".")[2])  # noqa: E731
        if max(map(places, new)) > max(map(places, old)):
            raise ValidationError(
                "the new numbers have more decimal places than the original's; pick givens that come out as evenly"
            )
        if max(map(float, new)) > max(20.0, 3 * max(map(float, old))):
            raise ValidationError("the new numbers are much larger than the original's; stay in the same range")
    else:
        if Counter(again.atoms) != Counter(template.atoms):
            raise ValidationError("protected spans changed")
        if cloze_signature(restored) != cloze_signature(template.source):
            raise ValidationError("cloze deletions changed")
    if Counter(map(_collapse, again.tags)) != Counter(map(_collapse, template.tags)):
        raise ValidationError("HTML tags changed")
    if _balanced(template.tags):
        if not _balanced(again.tags):
            raise ValidationError("HTML tags no longer nest properly")
    elif [_collapse(t) for t in again.tags] != [_collapse(t) for t in template.tags]:
        raise ValidationError("HTML tag order changed")
    if _stray_angles(again.free_text) > _stray_angles(template.free_text):
        raise ValidationError("stray < or > in output")

    before = plain_text(template.free_text.replace("\x00", " "))
    after = plain_text(again.free_text.replace("\x00", " "))
    if len(after) > max(len(before) * 2.5, len(before) + 80) or len(after) < len(before) * 0.35:
        raise ValidationError("length changed too much")

    # The sentence around a deletion must not give the hidden answer away.
    lowered_before, lowered_after = before.casefold(), after.casefold()
    for idx in [] if vary_numbers else template.cloze_atoms:
        answer = _norm(plain_text(template.visibles[idx]))
        if len(answer) >= 4 and lowered_after.count(answer) > lowered_before.count(answer):
            raise ValidationError("answer leaked into the sentence")

    if _norm(plain_text(restored)) == _norm(plain_text(template.source)):
        raise ValidationError("unchanged")
    return restored
