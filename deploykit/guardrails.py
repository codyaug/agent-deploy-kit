"""Guardrails that sit between the model and everything else.

Three jobs:
1. Spot sensitive data the customer types (card numbers, SSNs, emails, phones).
2. Redact it before it reaches logs, traces or outbound messages.
3. Decide when a conversation must go to a person instead of the agent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Card-like runs of 13-19 digits, optionally split by spaces or dashes.
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_PHONE = re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)")


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


@dataclass(frozen=True)
class Finding:
    kind: str
    start: int
    end: int


def find_sensitive(text: str) -> list[Finding]:
    found: list[Finding] = []
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            found.append(Finding("card_number", m.start(), m.end()))
    for m in _SSN.finditer(text):
        found.append(Finding("ssn", m.start(), m.end()))
    for m in _EMAIL.finditer(text):
        found.append(Finding("email", m.start(), m.end()))
    for m in _PHONE.finditer(text):
        if not any(f.start <= m.start() < f.end for f in found):
            found.append(Finding("phone", m.start(), m.end()))
    return sorted(found, key=lambda f: f.start)


def redact(text: str, kinds: tuple[str, ...] = ("card_number", "ssn", "email", "phone")) -> str:
    out, last = [], 0
    for f in find_sensitive(text):
        if f.kind not in kinds or f.start < last:
            continue
        out.append(text[last : f.start])
        out.append(f"[{f.kind.upper()}]")
        last = f.end
    out.append(text[last:])
    return "".join(out)


def redact_obj(obj, kinds=("card_number", "ssn", "email", "phone")):
    """Redact every string inside a nested structure."""
    if isinstance(obj, str):
        return redact(obj, kinds)
    if isinstance(obj, dict):
        return {k: redact_obj(v, kinds) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v, kinds) for v in obj]
    return obj


def forbidden_in(text: str, forbidden: tuple[str, ...]) -> list[str]:
    return sorted({f.kind for f in find_sensitive(text) if f.kind in forbidden})


def handoff_topic(text: str, topics: tuple[str, ...]) -> str | None:
    low = text.lower()
    for t in topics:
        if re.search(rf"\b{re.escape(t)}", low):
            return t
    return None
