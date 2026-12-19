"""Researcher agent: ranks scraped search suggestions and picks the best blog topics."""

import json
import logging

from agents.soul_loader import build_system_prompt
from core import merchant_config
from llm import route

log = logging.getLogger(__name__)


def analyze_and_pick_topics(
    merchant_id: str,
    trending_data: list[dict],
    recent_titles: list[str],
    count: int = 3,
) -> tuple[list[dict], dict]:
    """Ask the model to choose the top topics from the scraped keyword data, avoiding recent titles."""
    system_prompt = build_system_prompt(merchant_id, "researcher")

    trending_lines = []
    for i, item in enumerate(trending_data[:50], 1):
        source = item.get("source", "unknown")
        keyword = item.get("keyword", "")
        context = item.get("context", "")[:200]
        line = f"{i}. [{source}] {keyword}"
        if context:
            line += f" — {context}"
        trending_lines.append(line)
    
    trending_summary = "\n".join(trending_lines)

    dedup_section = ""
    if recent_titles:
        titles_list = "\n".join(f"  - {t}" for t in recent_titles[-10:])

        dedup_section = (
            f"\n## Recently Published (DO NOT REPEAT)\n"
            f"These topics have been covered recently. Pick DIFFERENT topics.\n"
            f"{titles_list}\n"
        )

    user_prompt = f"""Analyze the following trending keywords and search data, then select the TOP {count} best topics for an SEO blog post.

                    ## Trending Keywords & Search Data
                    {trending_summary}

                    {dedup_section}

                    ## Selection Criteria
                    1. **Search Volume Signal** — Keywords from Google Suggest indicate real user searches
                    2. **Business Relevance** — Must directly relate to the company's products/services
                    3. **Timeliness** — News-driven topics get bonus points for urgency
                    4. **Low Competition Opportunity** — Long-tail keywords with specific intent
                    5. **Conversion Potential** — Topics that naturally lead readers to the company's services

                    ## Output Format (JSON)
                    Return ONLY valid JSON:
                    {{
                        "topics": [
                            {{
                                "title": "Compelling, SEO-friendly blog title (under 70 chars)",
                                "primary_keyword": "main target keyword phrase",
                                "secondary_keywords": ["keyword2", "keyword3", "keyword4"],
                                "angle": "The unique angle/perspective for this article",
                                "why": "Why this topic is worth writing now (1-2 sentences)",
                                "estimated_word_count": 1200
                            }}
                        ]
                    }}"""
    
    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    llm_result = route("topic", mcfg).complete(
        system=system_prompt,
        user=user_prompt,
        temperature=0.4,
        max_tokens=2000,
        json_mode=True,
        label="researcher",
    )
    usage = {
        "prompt_tokens": llm_result.prompt_tokens,
        "completion_tokens": llm_result.completion_tokens,
        "cost": llm_result.cost,
    }

    try:
        result = json.loads(llm_result.text)
        topics = result.get("topics", [])[:count]
    except json.JSONDecodeError:
        log.error("[%s] Researcher returned invalid JSON: %s",
                  merchant_id, llm_result.text[:200])
        topics = []

    log.info("[%s] Researcher picked %d candidate topics", merchant_id, len(topics))
    return topics, usage
