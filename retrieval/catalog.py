"""Product catalog retrieval by keyword overlap. A handful of structured products does not need embeddings."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import config as cfg

log = logging.getLogger(__name__)

_STOPWORDS = frozenset(
    "a an the of for to in on at and or but with your you my it that this is are do does"
    " how what why when which best guide".split()
)


def _tokens(text: str, extra_stopwords: frozenset[str] = frozenset()) -> set[str]:
    words = re.split(r"[^A-Za-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 1 and w not in _STOPWORDS and w not in extra_stopwords}


def _attribute_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)


def load_catalog(merchant_id: str) -> dict[str, Any]:
    """Read merchants/<id>/catalog.json; an empty dict when the merchant has none."""
    path = cfg.MERCHANTS_DIR / merchant_id / "catalog.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        log.error("[%s] catalog.json cannot be parsed (grounding check will be skipped): %s", merchant_id, e)
        return {}
    if not isinstance(data.get("products"), list):
        log.error("[%s] catalog.json has no products array (grounding check will be skipped)", merchant_id)
        return {}
    return data


def catalog_prices(catalog: dict) -> set[float]:
    """Every valid price in the catalog: the allow-list for the grounding check."""
    prices: set[float] = set()
    for p in catalog.get("products") or []:
        v = p.get("price_usd")
        if isinstance(v, (int, float)):
            prices.add(float(v))
    return prices


def retrieve(topic: dict, catalog: dict, top_n: int = 3) -> list[dict]:
    """Score products by keyword overlap with the topic and return the top ones."""
    products = catalog.get("products") or []
    if not products:
        return []

    query_parts = [
        str(topic.get("title") or ""),
        str(topic.get("primary_keyword") or ""),
        " ".join(str(k) for k in (topic.get("secondary_keywords") or [])),
        str(topic.get("angle") or ""),
    ]
    stop = frozenset(str(w).lower() for w in catalog.get("stopwords") or [])
    query = _tokens(" ".join(query_parts), stop)
    if not query:
        log.info("empty retrieval query, returning the first %d catalog entries", top_n)
        return products[:top_n]

    scored: list[tuple[int, dict]] = []
    for p in products:
        name_hits = len(query & _tokens(p.get("name", ""), stop))
        attributes = " ".join(_attribute_text(v) for v in (p.get("attributes") or {}).values())
        other_hits = len(query & _tokens(f"{attributes} {p.get('sku', '')}", stop))
        score = name_hits * 2 + other_hits
        scored.append((score, p))

    scored.sort(key=lambda kv: -kv[0])
    picked = [p for score, p in scored[:top_n]]
    log.info("catalog retrieval hits: %s",
             ", ".join(f"{p.get('name')}(score {s})" for s, p in scored[:top_n]))

    return picked


def build_catalog_brief(topic: dict, catalog: dict, top_n: int = 3) -> str:
    """The catalog section injected into the copywriter prompt; empty when there is no catalog."""
    picked = retrieve(topic, catalog, top_n=top_n)
    if not picked:
        return ""

    currency = catalog.get("currency", "USD")
    lines = [
        "## Product Catalog (the ONLY source of truth for prices and product facts)",
        "",
        "These are the real products relevant to this topic. An automated check runs after "
        "you write: every price that appears in your article must match this list exactly, "
        "or the draft is rejected and sent back.",
        "",
    ]
    for p in picked:
        entry = [f"- **{p.get('name')}** ({p.get('sku')}): {currency} {p.get('price_usd')}"]
        for key, value in (p.get("attributes") or {}).items():
            entry.append(f"  {key}: {_attribute_text(value)}")
        entry.append(f"  page: {p.get('url')}")
        lines.append("\n".join(entry))
    lines += [
        "",
        "Rules for using this:",
        "- Quote a price ONLY if it is in the list above, and quote it exactly.",
        "- If you want to talk about cost but the number you need is not here, "
        "describe it qualitatively instead (\"priced below a full overhaul\"); "
        "do NOT estimate, average, or round a number into existence.",
        "- Never invent a SKU or a product detail that is not listed.",
        "- Link to the product pages above when you mention a product.",
    ]
    return "\n".join(lines)
