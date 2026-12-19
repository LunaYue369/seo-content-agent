"""Channel derivation: one cheap model call per channel, validated by the same deterministic checks as the article."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from core import merchant_config
from eval.deterministic import DeterministicReport, check_channel_content
from llm import route
from retrieval.catalog import build_catalog_brief, load_catalog

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChannelSpec:

    """What one channel needs: fields, length limits and instructions. Adding a channel is adding one of these."""
    name: str
    label: str
    fields: dict[str, int | None]
    headline_fields: tuple[str, ...]
    allow_emoji: bool
    guidance: str


_SPECS: dict[str, ChannelSpec] = {
    "email": ChannelSpec(
        name="email",
        label="Email campaign",
        fields={"subject": 50, "preview_text": 100, "body": 700},
        headline_fields=("subject", "preview_text"),
        allow_emoji=False,
        guidance=(
            "Write a marketing campaign email. The subject line must earn the open without "
            "clickbait: name the concrete thing the reader gets. preview_text continues the "
            "subject, it does not repeat it. body is 2-3 short paragraphs in plain sentences, "
            "ending with one clear call to action. No markdown, no headings, no emoji."
        ),
    ),
    "social": ChannelSpec(
        name="social",
        label="Instagram caption",
        fields={"caption": 300, "hashtags": 120},
        headline_fields=("caption",),
        allow_emoji=True,
        guidance=(
            "Write one Instagram caption. Open with a line that works on its own, because "
            "everything after it is hidden behind 'more'. Conversational, no hard sell. "
            "A couple of emoji are fine. hashtags is 4-6 space-separated tags, each starting "
            "with '#', relevant rather than generic."
        ),
    ),
}


@dataclass
class ChannelAtom:

    """One derived piece of channel content with its own check report."""
    channel: str
    label: str
    content: dict[str, str] = field(default_factory=dict)
    report: DeterministicReport | None = None
    blocked: bool = False
    attempts: int = 0
    cost: float = 0.0


def _truncate_note(spec: ChannelSpec, content: dict[str, str]) -> list[str]:
    notes = []
    for f, limit in spec.fields.items():
        if limit is None:
            continue
        n = len(content.get(f, ""))
        if n > limit:
            notes.append(f"{f} is {n} characters, over the limit of {limit}; shorten it")
    return notes


def _build_prompt(spec: ChannelSpec, blog_data: dict, topic: dict,
                  catalog_brief: str, fix_issues: list[str]) -> str:
    field_lines = "\n".join(
        f'  "{f}": "…"' + (f"   (max {lim} characters)" if lim else "")
        for f, lim in spec.fields.items()
    )
    fix_block = ""
    if fix_issues:
        bullets = "\n".join(f"- {i}" for i in fix_issues)
        fix_block = (
            "\n## Your previous attempt was rejected by an automated check\n"
            f"{bullets}\n"
            "Fix exactly these problems. Do not change anything that was not flagged.\n"
        )

    return f"""Derive one piece of channel content from an article that has already been published.

## Article (this is the single source of truth — do not add facts it does not contain)
Title: {blog_data.get('title', '')}
Summary: {blog_data.get('excerpt', '')}
Primary keyword: {topic.get('primary_keyword', '')}
{catalog_brief}
## Channel
{spec.guidance}
{fix_block}
## Output Format (JSON)
Return ONLY valid JSON with exactly these keys:
{{
{field_lines}
}}

Hard rules, enforced by an automated check after you answer:
- Every price you mention must come from the product catalog above, quoted exactly.
  If the number you want is not there, describe it qualitatively instead.
- No absolute promises ("100% guaranteed", "never fades", "lasts forever").
- Never describe a body as a problem to hide or flatter."""


def derive_channel(
    merchant_id: str,
    blog_data: dict,
    topic: dict,
    channel: str,
    *,
    merchant_cfg: dict,
    max_attempts: int = 2,
) -> ChannelAtom:
    """Derive one channel's content and validate it; failed checks are fed back for another attempt."""
    spec = _SPECS.get(channel)
    if not spec:
        log.warning("[%s] unknown channel %r, skipped (known: %s)",
                    merchant_id, channel, ", ".join(_SPECS))
        return ChannelAtom(channel=channel, label=channel, blocked=True)

    brand_terms = (merchant_cfg.get("brand_voice") or {}).get("forbidden_terms") or []
    catalog = load_catalog(merchant_id)
    catalog_brief = build_catalog_brief(topic, catalog, top_n=2) if catalog else ""

    atom = ChannelAtom(channel=spec.name, label=spec.label)
    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    issues: list[str] = []

    for attempt in range(1, max_attempts + 1):
        atom.attempts = attempt
        prompt = _build_prompt(spec, blog_data, topic, catalog_brief, issues)
        try:
            result = route("channel", mcfg).complete(
                system=(f"You adapt already-written content for one specific channel. "
                        f"You never invent facts. You return only JSON."),
                user=prompt,
                temperature=0.7,
                max_tokens=900,
                json_mode=True,
                label=f"channel_{spec.name}",
            )
        except Exception as e:
            log.warning("[%s] channel derivation call failed for %s (attempt %d): %s: %s",
                        merchant_id, spec.name, attempt, type(e).__name__, e)
            atom.blocked = True
            return atom

        atom.cost += result.cost

        try:
            parsed = json.loads(result.text)
        except json.JSONDecodeError:
            log.warning("[%s] channel derivation for %s returned invalid JSON (attempt %d)",
                        merchant_id, spec.name, attempt)
            issues = ["Return valid JSON only."]
            continue
        if not isinstance(parsed, dict):
            issues = ["Return a JSON object, not an array."]
            continue

        content = {
            f: re.sub(r"\s+", " ", str(parsed.get(f, ""))).strip()
            for f in spec.fields
        }
        missing = [f for f, v in content.items() if not v]
        if missing:
            issues = [f"Field '{f}' was empty — it is required." for f in missing]
            continue

        atom.content = content

        headline = {f: v for f, v in content.items() if f in spec.headline_fields}
        body = {f: v for f, v in content.items() if f not in spec.headline_fields}
        report = check_channel_content(
            headline, body,
            brand_terms=brand_terms, catalog=catalog, allow_emoji=spec.allow_emoji,
        )
        length_notes = _truncate_note(spec, content)
        atom.report = report

        if report.hard_ok and not length_notes:
            log.info("[%s] channel derivation for %s passed (attempt %d, $%.4f so far)",
                     merchant_id, spec.label, attempt, atom.cost)
            for f, v in content.items():
                log.info("[%s]   %s: %s", merchant_id, f, v[:90])
            return atom

        issues = list(report.hard_failures) + length_notes
        log.warning("[%s] channel derivation for %s failed checks (attempt %d): %s",
                    merchant_id, spec.label, attempt, "; ".join(issues)[:200])

    atom.blocked = True
    log.warning("[%s] channel derivation for %s never passed; marked unusable (the article is unaffected)",
                merchant_id, spec.label)
    return atom


def derive_all(
    merchant_id: str,
    blog_data: dict,
    topic: dict,
    *,
    merchant_cfg: dict,
) -> list[ChannelAtom]:
    """Derive every channel listed in merchant.json. Returns an empty list when none is configured."""
    channels = merchant_cfg.get("channels") or []
    if not channels:
        return []
    log.info("[%s] deriving channels: %s", merchant_id, ", ".join(channels))
    return [
        derive_channel(merchant_id, blog_data, topic, ch, merchant_cfg=merchant_cfg)
        for ch in channels
    ]
