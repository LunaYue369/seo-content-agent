"""Competitor research: searches the chosen topic, reads the top pages and summarises them for the copywriter."""

import json
import logging
import re
import urllib.request
import urllib.error
import urllib.parse
from html.parser import HTMLParser

from core import merchant_config
from llm import route

log = logging.getLogger(__name__)

_MAX_PAGES = 3
_MAX_CHARS_PER_PAGE = 5000
_FETCH_TIMEOUT = 8


class _TextExtractor(HTMLParser):

    def __init__(self):
        super().__init__()
        self._text_parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "footer", "header"):
            self._skip = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "footer", "header"):
            self._skip = False

    def handle_data(self, data):
        if not self._skip:
            text = data.strip()
            if text:
                self._text_parts.append(text)

    def get_text(self) -> str:
        return " ".join(self._text_parts)


def _html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        return extractor.get_text()
    except Exception:
        return re.sub(r'<[^>]+>', ' ', html)


_SKIP_DOMAINS = (
    "google.com", "youtube.com", "facebook.com", "twitter.com",
    "duckduckgo.com", ".pdf", ".doc", "wikipedia.org",
)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def _keep_url(url: str, collected: list[str]) -> bool:
    if any(skip in url for skip in _SKIP_DOMAINS):
        return False
    return url not in collected


def _google_search_urls(query: str, num_results: int = 5) -> list[str]:
    encoded = urllib.parse.quote(query)
    url = f"https://www.google.com/search?q={encoded}&num={num_results}&hl=en"

    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept-Language": "en-US,en;q=0.9",
    })

    try:
        with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        log.warning("Google search failed [%s]: %s", query, exc)
        return []

    urls: list[str] = []
    for match in re.finditer(r'href="/url\?q=(https?://[^"&]+)', html):
        found_url = urllib.parse.unquote(match.group(1))
        if _keep_url(found_url, urls):
            urls.append(found_url)
        if len(urls) >= num_results:
            break

    log.info("Google search [%s]: %d result links", query, len(urls))
    return urls


def _ddg_search_urls(query: str, num_results: int = 5) -> list[str]:
    encoded = urllib.parse.quote(query)
    url = f"https://html.duckduckgo.com/html/?q={encoded}"

    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept-Language": "en-US,en;q=0.9",
    })

    try:
        with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        log.warning("DuckDuckGo search failed [%s]: %s", query, exc)
        return []

    urls: list[str] = []
    patterns = (
        r'uddg=([^"&]+)',
        r'class="result__a"[^>]*href="(https?://[^"]+)"',
    )
    for pattern in patterns:
        for match in re.finditer(pattern, html):
            found_url = urllib.parse.unquote(match.group(1))
            if not found_url.startswith("http"):
                continue
            if _keep_url(found_url, urls):
                urls.append(found_url)
            if len(urls) >= num_results:
                break
        if len(urls) >= num_results:
            break

    log.info("DuckDuckGo search [%s]: %d result links", query, len(urls))
    return urls


def _search_urls(query: str, num_results: int = 5) -> list[str]:
    urls = _google_search_urls(query, num_results=num_results)
    if urls:
        return urls

    log.warning("Google returned nothing, falling back to DuckDuckGo [%s]", query)
    return _ddg_search_urls(query, num_results=num_results)


def _fetch_page_text(url: str) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    })

    try:
        with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
            raw = resp.read(200_000)
            content_type = resp.headers.get("Content-Type", "")
            if "charset=" in content_type:
                charset = content_type.split("charset=")[-1].split(";")[0].strip()
            else:
                charset = "utf-8"
            html = raw.decode(charset, errors="replace")
    except Exception as exc:
        log.warning("could not fetch page [%s]: %s", url[:80], exc)
        return ""

    text = _html_to_text(html)
    return text[:_MAX_CHARS_PER_PAGE]


def _summarize_research(
    merchant_id: str,
    topic_title: str,
    primary_keyword: str,
    page_texts: list[dict],
) -> tuple[str, dict]:
    articles_text = ""
    for i, page in enumerate(page_texts, 1):
        articles_text += f"\n--- Article {i} (from: {page['url'][:80]}) ---\n"
        articles_text += page["text"][:3000]
        articles_text += "\n"

    user_prompt = f"""I'm writing an SEO blog post titled: "{topic_title}"
Target keyword: "{primary_keyword}"

Below are excerpts from top-ranking competitor articles on this topic. Analyze them and extract:

1. **Key Data Points** — specific numbers, statistics, costs, measurements mentioned
2. **Unique Angles** — perspectives or arguments that stand out
3. **Common Structure** — what sections/topics do most articles cover?
4. **Content Gaps** — what do these articles MISS that our article should include?
5. **Expert Claims** — any authority-building facts, certifications, or industry standards mentioned

## Competitor Articles
{articles_text}

## Output Instructions
- Return a concise research brief (300-500 words)
- Focus on FACTS and DATA, not opinions
- Do NOT copy any sentences verbatim — paraphrase and synthesize
- Highlight anything that could make our article BETTER than these competitors
- Format as plain text with bullet points, ready to be injected into a copywriter's brief"""

    try:
        mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
        result = route("research", mcfg).complete(
            system="You are a content research analyst. Extract key insights from competitor articles to help write a superior blog post.",
            user=user_prompt,
            temperature=0.3,
            max_tokens=1500,
            label="web_researcher",
        )
        usage = {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "cost": result.cost,
        }

        brief = result.text.strip()
        log.info("[%s] web research summarised: %d chars", merchant_id, len(brief))
        return brief, usage

    except Exception as exc:
        log.error("[%s] web research LLM call failed: %s", merchant_id, exc)
        return "", {}


def research_topic(
    merchant_id: str,
    topic: dict,
) -> str:
    """Research a topic on the web and return a brief; an empty string when nothing could be fetched."""
    title = topic.get("title", "")
    primary_kw = topic.get("primary_keyword", "")

    if not primary_kw:
        log.warning("[%s] web research skipped: no primary keyword", merchant_id)
        return ""

    log.info("[%s] web research started: '%s'", merchant_id, primary_kw)

    try:
        urls = _search_urls(primary_kw, num_results=5)
        if not urls:
            log.error("[%s] web research: neither Google nor DuckDuckGo returned results, continuing without it [%s]",
                      merchant_id, primary_kw)
            return ""

        page_texts = []
        for url in urls[:_MAX_PAGES]:
            text = _fetch_page_text(url)
            if text and len(text) > 200:
                page_texts.append({"url": url, "text": text})

        if not page_texts:
            log.warning("[%s] web research: every page fetch failed", merchant_id)
            return ""

        log.info("[%s] web research: %d pages fetched", merchant_id, len(page_texts))

        brief, _ = _summarize_research(merchant_id, title, primary_kw, page_texts)
        return brief

    except Exception as exc:
        log.error("[%s] web research failed: %s", merchant_id, exc)
        return ""
