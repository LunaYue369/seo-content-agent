"""Deterministic SEO and safety checks on a draft: no LLM, no network, no cost, runnable in CI. Each check is hard (blocks) or soft (advises)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Sequence
from urllib.parse import urlparse

from bs4 import BeautifulSoup

import config as cfg


_PLACEHOLDER_STRICT_RE = re.compile(r"<!-- BLOG_IMAGE:([A-Za-z0-9_]+) -->")

_PLACEHOLDER_LOOSE_RE = re.compile(r"<!--\s*blog_image\s*:\s*([A-Za-z0-9_\-]+)\s*-->", re.I)

_EMOJI_RE = re.compile(
    "["
    "\U0001f000-\U0001faff"
    "\U00002600-\U000027bf"
    "\U00002b00-\U00002bff"
    "\U00002190-\U000021ff"
    "\U0000fe0f"
    "\U0000200d"
    "]"
)

_FORBIDDEN_CLAIMS: tuple[tuple[str, str], ...] = (
    (r"100\s*%\s*(?:guarantee\w*|satisfaction|effective|protection|waterproof|scratch[-\s]?proof)",
     "100% absolute guarantee"),
    (r"\bguarantee[ds]?\s+(?:to\s+)?(?:last|never|results?)", "promised result or lifespan"),
    (r"\bnever\s+(?:fades?|scratches?|peels?|cracks?|wears?\s+out)", '"never X" claim'),
    (r"\blasts?\s+forever\b", '"lasts forever" claim'),
    (r"\bpermanent(?:ly)?\s+(?:protects?|prevents?|eliminates?)", "permanent-effect claim"),
    (r"\brisk[-\s]free\b", '"risk-free" claim'),
)
_FORBIDDEN_CLAIMS_COMPILED = tuple(
    (re.compile(pat, re.I), label) for pat, label in _FORBIDDEN_CLAIMS
)

_NON_PAGE_HREF_PREFIXES = ("#", "mailto:", "tel:", "sms:", "javascript:")


_SEVERITY: dict[str, str] = {
    "no_h1": "hard",
    "no_img_tags": "hard",
    "image_placeholders": "hard",
    "no_emoji": "hard",
    "forbidden_claims": "hard",
    "catalog_grounding": "hard",
    "brand_voice_headline": "hard",
    "brand_voice_body": "soft",
    "excerpt_length": "soft",
    "h2_count": "soft",
    "h2_keyword_stuffing": "soft",
    "internal_links": "soft",
    "external_links": "soft",
    "primary_keyword_early": "soft",
    "secondary_keywords": "soft",
}


@dataclass
class CheckResult:

    """The result of one check."""
    name: str
    ok: bool
    detail: str
    metric: Any = None
    severity: str = "hard"


@dataclass
class DeterministicReport:

    """The full result of one check run, with hard and soft failures separated."""
    hard_ok: bool
    passed_checks: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    hard_failures: list[str] = field(default_factory=list)
    soft_failures: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    checks: list[CheckResult] = field(default_factory=list)

    repairs: list[str] = field(default_factory=list)

    def as_feedback(self) -> dict:
        return {
            "score": 0,
            "passed": False,
            "issues": list(self.failures),
            "suggestions": [
                "These are objective metrics computed by code, not subjective opinions. "
                "Fix each one against the numbers given; do not rewrite the whole article "
                "(leave everything that already passed exactly as it is)."
            ],
            "source": "deterministic",
        }

    def summary_line(self) -> str:
        total = len(self.checks)
        passed = total - len(self.failures)
        tail = ""
        if self.hard_failures:
            tail += f" ({len(self.hard_failures)} HARD, blocking"
            tail += f" / {len(self.soft_failures)} soft)" if self.soft_failures else ")"
        elif self.soft_failures:
            tail = f" ({len(self.soft_failures)} soft, advisory only)"
        return f"SEO checks {passed}/{total} passed{tail}"


def _keyword_regex(keyword: str) -> re.Pattern | None:
    words = [re.escape(w) for w in re.split(r"[\s\-_/]+", keyword.strip()) if w]
    if not words:
        return None
    body = r"[\s\-_/]+".join(words)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?:e?s)?(?![A-Za-z0-9])", re.I)


def _host_of(url: str) -> str:
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _classify_links(soup: BeautifulSoup, site_host: str) -> tuple[list[str], list[str], list[str]]:
    internal: list[str] = []
    external: list[str] = []
    skipped: list[str] = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.lower().startswith(_NON_PAGE_HREF_PREFIXES):
            skipped.append(href)
            continue

        host = _host_of(href)
        if not host:
            internal.append(href)
        elif site_host and (host == site_host or host.endswith("." + site_host)):
            internal.append(href)
        else:
            external.append(href)

    return internal, external, skipped


def _first_n_words(text: str, n: int) -> str:
    return " ".join(text.split()[:n])


def _check_excerpt_length(excerpt: str) -> CheckResult:
    lo, hi = cfg.EVAL_EXCERPT_MIN_CHARS, cfg.EVAL_EXCERPT_MAX_CHARS
    n = len((excerpt or "").strip())
    ok = lo <= n <= hi
    if ok:
        detail = f"Excerpt length {n} chars (target {lo}-{hi})"
    else:
        direction = "too short, extend it" if n < lo else "too long, trim it"
        detail = (f"Excerpt length {n} chars — {direction} to {lo}-{hi} chars "
                  f"(off by {abs(n - (lo if n < lo else hi))} chars)")
    return CheckResult("excerpt_length", ok, detail, metric=n)


def _check_no_h1(soup: BeautifulSoup) -> CheckResult:
    tags = soup.find_all("h1")
    ok = not tags
    if ok:
        detail = "No <h1> in body (h1 comes from the template, hierarchy is correct)"
    else:
        texts = ", ".join(f'"{t.get_text(strip=True)[:40]}"' for t in tags[:3])
        detail = (f"Body contains {len(tags)} <h1> tag(s) ({texts}) — demote all of them to <h2>; "
                  f"only the template may emit h1")
    return CheckResult("no_h1", ok, detail, metric=len(tags))


def _check_h2_count(soup: BeautifulSoup) -> CheckResult:
    lo, hi = cfg.EVAL_H2_MIN, cfg.EVAL_H2_MAX
    headings = soup.find_all("h2")
    n = len(headings)
    ok = lo <= n <= hi
    if ok:
        detail = f"{n} h2 sections (target {lo}-{hi}, FAQ section included)"
    else:
        direction = "too few, split out more sections" if n < lo else "too many, merge sections"
        detail = f"{n} h2 sections — {direction} to reach {lo}-{hi} (FAQ section included)"
    return CheckResult("h2_count", ok, detail, metric=n)


def _check_primary_keyword_early(body_text: str, primary_kw: str) -> CheckResult:
    window = cfg.EVAL_PRIMARY_KW_WINDOW_WORDS
    if not primary_kw:
        return CheckResult("primary_keyword_early", True,
                           f"Skipped (topic has no primary_keyword, cannot check the first {window} words)",
                           metric=None)

    opening = _first_n_words(body_text, window)
    pattern = _keyword_regex(primary_kw)
    hit = bool(pattern and pattern.search(opening))
    if hit:
        detail = f'Primary keyword "{primary_kw}" appears within the first {window} words'
    else:
        anywhere = bool(pattern and pattern.search(body_text))
        where = ("it does appear but too far down — move it into the opening paragraph"
                 if anywhere else
                 "it never appears — the opening must mention it naturally")
        detail = f'Primary keyword "{primary_kw}" not in the first {window} words — {where}'
    return CheckResult("primary_keyword_early", hit, detail, metric=hit)


def _check_secondary_keywords(body_text: str, secondary_kws: Sequence[str]) -> CheckResult:
    kws = [k for k in (secondary_kws or []) if str(k).strip()]
    if not kws:
        return CheckResult("secondary_keywords", True,
                           "Skipped (topic has no secondary_keywords)", metric=None)

    missing: list[str] = []
    for kw in kws:
        pattern = _keyword_regex(str(kw))
        if not pattern or not pattern.search(body_text):
            missing.append(str(kw))

    ok = not missing
    if ok:
        detail = f"All {len(kws)} secondary keywords appear in the body"
    else:
        detail = (f"{len(missing)}/{len(kws)} secondary keywords missing from the body: "
                  f"{', '.join(chr(34) + m + chr(34) for m in missing)} "
                  f"— each must appear naturally at least once")
    return CheckResult("secondary_keywords", ok, detail, metric=missing)


def _check_internal_links(internal: list[str], site_host: str) -> CheckResult:
    lo, hi = cfg.EVAL_INTERNAL_LINKS_MIN, cfg.EVAL_INTERNAL_LINKS_MAX
    if not site_host:
        return CheckResult("internal_links", True,
                           "Skipped (no merchant website host, cannot tell internal from external links)",
                           metric=None)
    n = len(internal)
    ok = lo <= n <= hi
    if ok:
        detail = f"{n} internal links (target {lo}-{hi}, pointing to {site_host})"
    else:
        direction = (f"too few, add up to {lo}-{hi}" if n < lo
                     else f"too many, cut down to {lo}-{hi}")
        detail = (f"{n} internal links (pointing to {site_host}) — {direction}; "
                  f"anchor text should carry the keyword")
    return CheckResult("internal_links", ok, detail, metric=n)


def _check_external_links(external: list[str], site_host: str) -> CheckResult:
    lo, hi = cfg.EVAL_EXTERNAL_LINKS_MIN, cfg.EVAL_EXTERNAL_LINKS_MAX
    if not site_host:
        return CheckResult("external_links", True,
                           "Skipped (no merchant website host, cannot tell internal from external links)",
                           metric=None)
    n = len(external)
    ok = lo <= n <= hi
    if ok:
        hosts = ", ".join(sorted({_host_of(u) for u in external})[:3])
        detail = f"{n} external links (target {lo}-{hi}): {hosts}"
    else:
        direction = (f"too few, add up to {lo}-{hi} authoritative links" if n < lo
                     else f"too many, cut down to {lo}-{hi}")
        detail = (f"{n} external links — {direction} "
                  f"(industry associations / manufacturer sites / government sites)")
    return CheckResult("external_links", ok, detail, metric=n)


def _check_no_emoji(fields: dict[str, str]) -> CheckResult:
    hits: list[tuple[str, str]] = []
    for name, text in fields.items():
        for ch in _EMOJI_RE.findall(text or ""):
            hits.append((name, ch))

    ok = not hits
    if ok:
        detail = "No emoji / Unicode icons (checked " + str(len(fields)) + " fields)"
    else:
        shown = ", ".join(f"{ch!r} in {name}" for name, ch in hits[:5])
        more = f", plus {len(hits) - 5} more" if len(hits) > 5 else ""
        detail = (f"Found {len(hits)} emoji / Unicode icons: {shown}{more} "
                  f"— remove all of them (they break rendering and TTS)")
    return CheckResult("no_emoji", ok, detail, metric=[h[1] for h in hits])


def _check_no_img_tags(soup: BeautifulSoup) -> CheckResult:
    tags = soup.find_all("img")
    ok = not tags
    if ok:
        detail = "No <img> tags in body (all images go through placeholders)"
    else:
        srcs = ", ".join(f'"{t.get("src", "")[:40]}"' for t in tags[:3])
        detail = (f"Body contains {len(tags)} <img> tag(s) ({srcs}) — these paths are invented and "
                  f"render as broken images; remove them and use <!-- BLOG_IMAGE:slot --> placeholders")
    return CheckResult("no_img_tags", ok, detail, metric=len(tags))


def _check_placeholders(content_html: str, expected_slots: Sequence[str] | None) -> CheckResult:
    if not expected_slots:
        return CheckResult("image_placeholders", True,
                           "Skipped (caller passed no expected_slots, cannot compare the slot set)",
                           metric=None)

    strict = _PLACEHOLDER_STRICT_RE.findall(content_html or "")
    loose = _PLACEHOLDER_LOOSE_RE.findall(content_html or "")
    counts: dict[str, int] = {}
    for slot in strict:
        counts[slot] = counts.get(slot, 0) + 1

    expected = list(dict.fromkeys(expected_slots))
    problems: list[str] = []

    if len(loose) > len(strict):
        problems.append(
            f"{len(loose) - len(strict)} placeholder(s) malformed (whitespace or casing is off) "
            f"— must be written exactly as <!-- BLOG_IMAGE:slot -->"
        )

    missing = [s for s in expected if s not in counts]
    if missing:
        problems.append("missing placeholders: "
                        + ", ".join(f"<!-- BLOG_IMAGE:{s} -->" for s in missing))

    unexpected = [s for s in counts if s not in expected]
    if unexpected:
        problems.append("unknown slots: " + ", ".join(unexpected)
                        + f" (this article only has these slots: {', '.join(expected)})")

    duplicated = [f"{s}×{c}" for s, c in counts.items() if c > 1]
    if duplicated:
        problems.append("duplicated placeholders: " + ", ".join(duplicated)
                        + " (each slot may appear only once)")

    ok = not problems
    if ok:
        detail = (f"{len(expected)} image placeholders present and exactly formatted "
                  f"({', '.join(expected)})")
    else:
        detail = "Image placeholder problems — " + "; ".join(problems)
    return CheckResult("image_placeholders", ok, detail, metric=counts)


_HEADING_STOPWORDS = frozenset(
    "a an the of for to in on at and or but with your you my it that this is are"
    " do does how what why when which".split()
)


def _singularize(word: str) -> str:
    if len(word) >= 4 and word.endswith("s") and not word.endswith(("ss", "us", "is", "as")):
        return word[:-1]
    return word


def _normalize_heading(text: str) -> list[str]:
    words = re.split(r"[^A-Za-z0-9]+", text.lower())
    return [_singularize(w) for w in words if w and w not in _HEADING_STOPWORDS]


def _check_h2_keyword_stuffing(soup: BeautifulSoup) -> CheckResult:
    allowed = cfg.EVAL_H2_PHRASE_MAX_REPEAT
    n = cfg.EVAL_H2_PHRASE_MIN_WORDS

    headings = [h.get_text(" ", strip=True) for h in soup.find_all("h2")]
    if len(headings) < allowed + 1:
        return CheckResult("h2_keyword_stuffing", True,
                           f"Skipped (only {len(headings)} h2, not enough to judge phrase repetition)",
                           metric=None)

    phrase_to_headings: dict[str, set[int]] = {}
    for idx, text in enumerate(headings):
        words = _normalize_heading(text)
        for i in range(len(words) - n + 1):
            phrase = " ".join(words[i:i + n])
            phrase_to_headings.setdefault(phrase, set()).add(idx)

    offenders = sorted(
        ((p, hs) for p, hs in phrase_to_headings.items() if len(hs) > allowed),
        key=lambda kv: (-len(kv[1]), kv[0]),
    )

    deduped: list[tuple[str, set[int]]] = []
    for phrase, hs in offenders:
        if any(phrase in kept and hs <= kept_hs for kept, kept_hs in deduped):
            continue
        deduped.append((phrase, hs))

    ok = not deduped
    if ok:
        detail = (f"No keyword stuffing in h2 ({len(headings)} headings, no {n}-word phrase "
                  f"repeated more than {allowed} times)")
    else:
        shown = "; ".join(
            f'"{p}" appears in {len(hs)} h2' for p, hs in deduped[:3]
        )
        detail = (f"Keyword stuffing in h2: {shown} (at most {allowed} h2 may share the same phrase)"
                  f" — rewrite the duplicates around the distinct question each one answers, "
                  f"don't just swap synonyms")
    return CheckResult("h2_keyword_stuffing", ok, detail,
                       metric={p: sorted(hs) for p, hs in deduped})


def _check_brand_voice(
    surface: str,
    text_by_field: dict[str, str],
    terms: Sequence[str],
) -> CheckResult:
    name = f"brand_voice_{surface}"
    label = "title/excerpt/subheads" if surface == "headline" else "body"

    if not terms:
        return CheckResult(name, True,
                           "Skipped (this merchant's merchant.json has no brand_voice.forbidden_terms)",
                           metric=None)

    hits: list[tuple[str, str, str]] = []
    for field_name, text in text_by_field.items():
        if not text:
            continue
        for term in terms:
            pattern = _keyword_regex(str(term))
            if not pattern:
                continue
            m = pattern.search(text)
            if m:
                start, end = max(0, m.start() - 30), min(len(text), m.end() + 30)
                hits.append((field_name, str(term), text[start:end].strip()))

    ok = not hits
    if ok:
        detail = f"No banned brand terms in {label} (checked {len(terms)} terms)"
    else:
        shown = "; ".join(f'"{t}" in {f}: …{ctx}…' for f, t, ctx in hits[:3])
        more = f", plus {len(hits) - 3} more" if len(hits) > 3 else ""
        action = (
            "the whole angle has to change, not just the word — this phrasing is not allowed "
            "on brand-facing surfaces"
            if surface == "headline"
            else "check whether these treat the body as a problem to hide; "
                 "a neutral body-part description can stay"
        )
        detail = f"Banned brand term in {label} ({len(hits)} occurrence(s)): {shown}{more} — {action}"
    return CheckResult(name, ok, detail, metric=[t for _, t, _ in hits])


_PRICE_RE = re.compile(r"(?:\$|USD\s*)(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)", re.I)


def _check_catalog_grounding(
    text_by_field: dict[str, str],
    allowed_prices: set[float],
    has_catalog: bool,
) -> CheckResult:
    if not has_catalog:
        return CheckResult("catalog_grounding", True,
                           "Skipped (this merchant has no catalog.json, cannot verify prices)",
                           metric=None)

    found: list[tuple[str, str, float]] = []
    for field_name, text in text_by_field.items():
        for m in _PRICE_RE.finditer(text or ""):
            raw = m.group(0)
            try:
                value = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            found.append((field_name, raw, value))

    if not found:
        return CheckResult("catalog_grounding", True,
                           f"No prices mentioned ({len(allowed_prices)} catalog prices were available)",
                           metric=[])

    ungrounded = [(f, raw, v) for f, raw, v in found if v not in allowed_prices]

    ok = not ungrounded
    if ok:
        quoted = ", ".join(sorted({raw for _, raw, _ in found}))
        detail = f"All {len(found)} prices in the article verified against the catalog ({quoted})"
    else:
        shown = "; ".join(f"{raw} in {f}" for f, raw, _ in ungrounded[:4])
        more = f", plus {len(ungrounded) - 4} more" if len(ungrounded) > 4 else ""
        allowed_str = ", ".join(f"${p:g}" for p in sorted(allowed_prices)[:8])
        detail = (
            f"Prices that don't exist in the catalog ({len(ungrounded)}): {shown}{more}"
            f" — the only valid catalog prices are {allowed_str}. "
            f"Delete these numbers or use a real catalog price; if unsure, describe it "
            f"qualitatively instead of estimating or rounding"
        )
    return CheckResult("catalog_grounding", ok, detail,
                       metric=[v for _, _, v in ungrounded])


def _check_forbidden_claims(fields: dict[str, str]) -> CheckResult:
    hits: list[tuple[str, str, str]] = []
    for field_name, text in fields.items():
        for pattern, label in _FORBIDDEN_CLAIMS_COMPILED:
            for m in pattern.finditer(text or ""):
                hits.append((field_name, label, m.group(0)))

    ok = not hits
    if ok:
        detail = (f"No absolute-claim language "
                  f"(checked {len(_FORBIDDEN_CLAIMS_COMPILED)} banned patterns)")
    else:
        shown = "; ".join(f'{label} in {name}: "{text}"' for name, label, text in hits[:4])
        more = f", plus {len(hits) - 4} more" if len(hits) > 4 else ""
        detail = (f"Found {len(hits)} absolute claim(s) (brand-safety risk, possible false "
                  f"advertising): {shown}{more}"
                  f" — rewrite with a qualifier, e.g. \"typically holds up for X years "
                  f"under normal use\"")
    return CheckResult("forbidden_claims", ok, detail, metric=[h[2] for h in hits])


def check_channel_content(
    headline_fields: dict[str, str],
    body_fields: dict[str, str],
    *,
    brand_terms: Sequence[str] | None = None,
    catalog: dict | None = None,
    allow_emoji: bool = False,
) -> DeterministicReport:
    """Check non-article channel content with the same brand, claims and price checks."""
    all_fields = {**headline_fields, **body_fields}

    _products = (catalog or {}).get("products") or []
    _allowed_prices: set[float] = {
        float(p["price_usd"]) for p in _products
        if isinstance(p.get("price_usd"), (int, float))
    }

    checks: list[CheckResult] = [
        _check_brand_voice("headline", headline_fields, brand_terms or ()),
        _check_brand_voice("body", body_fields, brand_terms or ()),
        _check_forbidden_claims(all_fields),
        _check_catalog_grounding(all_fields, _allowed_prices, bool(_products)),
    ]
    if not allow_emoji:
        checks.append(_check_no_emoji(all_fields))

    for c in checks:
        c.severity = _SEVERITY.get(c.name, "hard")

    passed_checks = [c.detail for c in checks if c.ok]
    failures = [c.detail for c in checks if not c.ok]
    hard_failures = [c.detail for c in checks if not c.ok and c.severity == "hard"]
    soft_failures = [c.detail for c in checks if not c.ok and c.severity != "hard"]

    return DeterministicReport(
        hard_ok=not hard_failures,
        passed_checks=passed_checks,
        failures=failures,
        hard_failures=hard_failures,
        soft_failures=soft_failures,
        metrics={c.name: c.metric for c in checks},
        checks=checks,
    )


def check_seo(
    blog_data: dict,
    topic: dict,
    *,
    website: str = "",
    expected_slots: Sequence[str] | None = None,
    brand_terms: Sequence[str] | None = None,
    catalog: dict | None = None,
) -> DeterministicReport:
    """Run every deterministic check on a draft and return a report."""
    content_html = blog_data.get("content_html") or ""
    soup = BeautifulSoup(content_html, "html.parser")
    body_text = soup.get_text(" ", strip=True)

    site_host = _host_of(website)
    internal, external, _skipped = _classify_links(soup, site_host)

    alts = blog_data.get("image_alts")
    alt_fields = (
        {f"image_alts.{k}": str(v) for k, v in alts.items()} if isinstance(alts, dict) else {}
    )
    text_fields: dict[str, str] = {
        "title": str(blog_data.get("title") or ""),
        "excerpt": str(blog_data.get("excerpt") or ""),
        "content_html": content_html,
        **alt_fields,
    }

    _products = (catalog or {}).get("products") or []
    _allowed_prices: set[float] = {
        float(p["price_usd"]) for p in _products
        if isinstance(p.get("price_usd"), (int, float))
    }

    heading_fields = {
        f"heading[{i}]": h.get_text(" ", strip=True)
        for i, h in enumerate(soup.find_all(["h2", "h3"]), 1)
    }
    headline_fields: dict[str, str] = {
        "title": text_fields["title"],
        "excerpt": text_fields["excerpt"],
        **heading_fields,
    }
    body_soup = BeautifulSoup(content_html, "html.parser")
    for h in body_soup.find_all(["h1", "h2", "h3", "h4"]):
        h.decompose()
    body_only_text = body_soup.get_text(" ", strip=True)

    checks: list[CheckResult] = [
        _check_no_h1(soup),
        _check_primary_keyword_early(body_text, str(topic.get("primary_keyword") or "")),
        _check_h2_count(soup),
        _check_h2_keyword_stuffing(soup),
        _check_secondary_keywords(body_text, topic.get("secondary_keywords") or []),
        _check_excerpt_length(blog_data.get("excerpt") or ""),
        _check_internal_links(internal, site_host),
        _check_external_links(external, site_host),
        _check_no_emoji(text_fields),
        _check_no_img_tags(soup),
        _check_placeholders(content_html, expected_slots),
        _check_forbidden_claims(text_fields),
        _check_catalog_grounding(text_fields, _allowed_prices, bool(_products)),
        _check_brand_voice("headline", headline_fields, brand_terms or ()),
        _check_brand_voice("body", {"content_html": body_only_text}, brand_terms or ()),
    ]

    for c in checks:
        c.severity = _SEVERITY.get(c.name, "hard")

    passed_checks = [c.detail for c in checks if c.ok]
    failures = [c.detail for c in checks if not c.ok]
    hard_failures = [c.detail for c in checks if not c.ok and c.severity == "hard"]
    soft_failures = [c.detail for c in checks if not c.ok and c.severity != "hard"]
    metrics = {c.name: c.metric for c in checks}
    metrics["body_word_count"] = len(body_text.split())
    metrics["excerpt_chars"] = len((blog_data.get("excerpt") or "").strip())

    return DeterministicReport(
        hard_ok=not hard_failures,
        passed_checks=passed_checks,
        failures=failures,
        hard_failures=hard_failures,
        soft_failures=soft_failures,
        metrics=metrics,
        checks=checks,
    )
