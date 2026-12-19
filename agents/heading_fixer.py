"""Targeted fix: rewrites only the H2 headings flagged for keyword stuffing and leaves the body untouched."""

from __future__ import annotations

import json
import logging
import re

import config as cfg
from core import merchant_config
from llm import route

log = logging.getLogger(__name__)

_H2_RE = re.compile(r"(<h2\b[^>]*>)(.*?)(</h2>)", re.S | re.I)

_PROTECTED_HEADINGS = ("frequentlyaskedquestions",)

_NUMBER_PREFIX_RE = re.compile(
    r"^\s*((?:step|part|tip|phase|stage|chapter|section)?\s*#?\s*\d{1,2}\s*[.)、:：\-–—]\s*)",
    re.I,
)


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"<[^>]+>", "", text).lower())


def _extract_headings(content_html: str) -> list[tuple[int, str]]:
    out = []
    for i, m in enumerate(_H2_RE.finditer(content_html)):
        inner = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        out.append((i, inner))
    return out


def _apply_headings(content_html: str, replacements: dict[int, str]) -> str:
    counter = {"i": -1}

    def _repl(m: re.Match) -> str:
        counter["i"] += 1
        i = counter["i"]
        if i in replacements:
            return f"{m.group(1)}{replacements[i]}{m.group(3)}"
        return m.group(0)

    return _H2_RE.sub(_repl, content_html)


def fix_stuffed_headings(
    merchant_id: str,
    blog_data: dict,
    stuffing_metric: dict,
    topic: dict,
) -> tuple[bool, str]:
    """Rewrite the stuffed headings in place. The model sees headings only, never the article body."""
    content_html = blog_data.get("content_html") or ""
    headings = _extract_headings(content_html)
    if not headings:
        return False, ""

    by_index = dict(headings)
    target_idx = [
        i for i, text in headings
        if _normalize(text) not in _PROTECTED_HEADINGS
    ]
    if len(target_idx) < 2:
        return False, ""

    phrases = list(stuffing_metric.keys())
    targets = [(i, by_index[i]) for i in target_idx]

    prefixes: dict[int, str] = {}
    stripped: list[tuple[int, str]] = []
    for i, text in targets:
        m = _NUMBER_PREFIX_RE.match(text)
        if m:
            prefixes[i] = m.group(1)
            stripped.append((i, text[m.end():]))
        else:
            stripped.append((i, text))
    targets = stripped

    numbered = "\n".join(f"{n}. {text}" for n, (_, text) in enumerate(targets, 1))
    phrase_list = ", ".join(f'"{p}"' for p in phrases)

    system_prompt = (
        "You rewrite blog section headings. You change ONLY the headings you are given. "
        "You never comment, never explain, never touch anything else."
    )
    user_prompt = f"""Below are ALL {len(targets)} section headings from one article.
Some of them repeat the same phrase(s) — {phrase_list} — which reads as keyword stuffing.

Headings:
{numbered}

Rewrite them as a SET so that:
1. No phrase of 3+ words is shared by more than 2 headings **across the whole list**.
   This is a property of the set, not of individual headings — check every heading
   against every other one before you answer.
2. Vary the sentence shape, not just the verb. "How to know / How to get /
   How to figure out" is the same heading three times, which is exactly the problem.
3. Each heading still says what that section actually answers. Do not make them generic.
4. Keep the topic's intent: primary keyword "{topic.get('primary_keyword', '')}".
   The keyword (or its head noun) may appear in AT MOST 2 headings — not in all of them.
5. Plain text only: no emoji, no markdown, no leading numbers, no trailing colon.
6. Similar length to the original (these are H2 headings, not sentences).
7. If a heading is already fine and creates no repetition, return it unchanged.

Return ONLY valid JSON, an object whose keys are the numbers above as strings:
{{"1": "heading", "2": "heading"}}  — include an entry for every number."""

    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    try:
        result = route("headings", mcfg).complete(
            system=system_prompt,
            user=user_prompt,
            temperature=0.6,
            max_tokens=800,
            json_mode=True,
            label="heading_fixer",
        )
    except Exception as e:
        log.warning("[%s] heading fix call failed (headings kept): %s: %s",
                    merchant_id, type(e).__name__, e)
        return False, ""

    try:
        parsed = json.loads(result.text)
    except json.JSONDecodeError:
        log.warning("[%s] heading fix returned invalid JSON (headings kept)", merchant_id)
        return False, ""
    if not isinstance(parsed, dict):
        log.warning("[%s] heading fix returned JSON that is not an object (headings kept)", merchant_id)
        return False, ""

    replacements: dict[int, str] = {}
    for n, (idx, old) in enumerate(targets, 1):
        new = parsed.get(str(n)) or parsed.get(n)
        if not isinstance(new, str):
            continue
        new = re.sub(r"\s+", " ", new).strip().strip(":：").strip()
        if not new:
            continue
        if _normalize(new) == _normalize(old):
            continue
        if len(new) > 120:
            continue
        new = _NUMBER_PREFIX_RE.sub("", new).strip()
        if idx in prefixes:
            new = prefixes[idx] + new
        replacements[idx] = new

    if len(replacements) < 2:
        log.warning("[%s] heading fix produced only %d usable changes (headings kept)",
                    merchant_id, len(replacements))
        return False, ""

    blog_data["content_html"] = _apply_headings(content_html, replacements)
    note = (f"Targeted fix: rewrote {len(replacements)} duplicated subheads "
            f"(headings only, body untouched; cost ${result.cost:.4f})")
    log.info("[%s] %s", merchant_id, note)
    for idx, new in replacements.items():
        log.info("[%s]   h2[%d]: %r → %r", merchant_id, idx, by_index[idx][:60], new[:60])
    return True, note
