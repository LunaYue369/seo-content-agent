"""Collects real search suggestions from Google autocomplete for a merchant's seed keywords."""

from __future__ import annotations

import json
import logging
import urllib.request
import urllib.error
import urllib.parse

log = logging.getLogger(__name__)


def scrape_google_suggest(seed_keywords: list[str], max_per_seed: int = 8) -> list[dict]:
    """Fetch autocomplete suggestions for each seed keyword."""
    items: list[dict] = []
    seen: set[str] = set()

    for seed in seed_keywords:
        try:
            encoded = urllib.parse.quote(seed)
            url = (
                f"https://suggestqueries.google.com/complete/search?"
                f"client=firefox&q={encoded}"
            )
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            })
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            suggestions = data[1] if len(data) > 1 else []

            count = 0
            for suggestion in suggestions[:max_per_seed]:
                normalized = suggestion.strip().lower()
                if normalized and normalized not in seen:
                    seen.add(normalized)
                    items.append({
                        "keyword": suggestion.strip(),
                        "source": "google_suggest",
                        "context": f"Autocomplete for: {seed}",
                    })
                    count += 1

            log.info("Google Suggest [%s]: %d suggestions", seed, count)

        except Exception as exc:
            log.warning("Google Suggest '%s' failed: %s", seed, exc)
            continue

    log.info("Google Suggest total: %d keywords", len(items))
    return items


def scrape_trending(seed_keywords: list[str], max_total: int = 30) -> list[dict]:
    """Scrape suggestions, falling back to the seed keywords when nothing comes back."""
    all_items: list[dict] = []

    try:
        all_items = scrape_google_suggest(seed_keywords)
        log.info("Google Suggest: %d unique items", len(all_items))
    except Exception as exc:
        log.error("Google Suggest failed: %s", exc)

    if not all_items:
        log.warning("no data returned, falling back to the seed keywords")
        for kw in seed_keywords[:max_total]:
            all_items.append({
                "keyword": kw,
                "source": "seed_keyword",
                "context": "Fallback: using seed keyword directly",
            })

    return all_items[:max_total]
