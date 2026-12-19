"""Deterministic repairs: what code can fix is never sent back to a model for a rewrite."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import config as cfg

log = logging.getLogger(__name__)

_DANGLING_TAIL = " ,;:—–-·/&|"


@dataclass
class RepairRecord:

    """A record of one repair: what was changed, from what to what."""
    field: str
    before_len: int
    after_len: int
    note: str


def repair_excerpt(blog_data: dict) -> RepairRecord | None:
    """Trim an over-long excerpt to the allowed range at a word boundary, in place. Returns None if unchanged."""
    lo, hi = cfg.EVAL_EXCERPT_MIN_CHARS, cfg.EVAL_EXCERPT_MAX_CHARS

    raw = blog_data.get("excerpt")
    if not isinstance(raw, str):
        return None

    s = raw.strip()
    before = len(s)

    if before <= hi:
        if s != raw:
            blog_data["excerpt"] = s
            return RepairRecord("excerpt", before_len=len(raw), after_len=before,
                                note=f"Excerpt whitespace trimmed ({len(raw)} → {before} chars)")
        return None

    window = s[:hi]
    cut = window.rfind(" ")
    if cut <= 0:
        log.warning("excerpt is %d characters but has no word boundary; not trimmed, left to the model", before)
        return None

    trimmed = window[:cut].rstrip(_DANGLING_TAIL)

    if len(trimmed) < lo:
        log.warning("excerpt is %d characters but trimming at a word boundary leaves %d (below the minimum %d); "
                    "not trimmed, left to the model", before, len(trimmed), lo)
        return None

    blog_data["excerpt"] = trimmed
    return RepairRecord(
        "excerpt", before_len=before, after_len=len(trimmed),
        note=(f"Excerpt was too long, auto-trimmed: {before} → {len(trimmed)} chars "
              f"(target {lo}-{hi}, no model call)"),
    )


def repair_all(blog_data: dict) -> list[RepairRecord]:
    """Run every deterministic repair and return the records."""
    records = [repair_excerpt(blog_data)]
    return [r for r in records if r is not None]
