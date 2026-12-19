"""Reviewer agent: scores a draft for SEO quality, readability and brand safety and returns revision feedback."""

import json
import logging

from agents.soul_loader import build_system_prompt
from core import merchant_config
from llm import route

log = logging.getLogger(__name__)


def review_blog(
    merchant_id: str,
    blog_data: dict,
    topic: dict,
    round_num: int = 1,
) -> tuple[dict, dict]:
    """Review a draft and return a score, a pass flag and feedback."""
    system_prompt = build_system_prompt(merchant_id, "reviewer")

    primary_kw = topic.get("primary_keyword", "")
    secondary_kws = topic.get("secondary_keywords", [])

    user_prompt = f"""Review the following SEO blog post draft (Round {round_num}).

                    ## Target Keywords
                    - Primary: {primary_kw}
                    - Secondary: {', '.join(secondary_kws)}

                    ## Blog Title
                    {blog_data.get('title', '')}

                    ## Blog Excerpt
                    {blog_data.get('excerpt', '')}

                    ## Blog Content (HTML)
                    {blog_data.get('content_html', '')}

                    ## SEO Slug
                    {blog_data.get('seo_slug', '')}

                    ## Tags
                    {', '.join(blog_data.get('tags', []))}

                    ## Review Checklist — Score Each Area (0-100)

                    ### 1. SEO Technical (30% weight)
                    - Primary keyword in title, H2s, first paragraph, and conclusion?
                    - Secondary keywords used naturally?
                    - Meta description (excerpt) compelling and under 160 chars?
                    - URL slug SEO-friendly?
                    - Proper heading hierarchy (H2 → H3)?

                    ### 2. Content Quality (40% weight)
                    - Expert-level depth with specific details, numbers, actionable advice?
                    - Engaging opening hook?
                    - Scannable structure (short paragraphs, lists, subheadings)?
                    - Strong CTA at the end?
                    - No fluff or generic filler paragraphs?

                    ### 3. Readability (15% weight)
                    - Clear, professional language?
                    - Appropriate for the target audience?
                    - Good flow between sections?
                    - Varied sentence structure?

                    ### 4. Brand Safety (15% weight)
                    - No false claims or guarantees?
                    - No competitor bashing?
                    - Factually accurate?
                    - Professional tone maintained?

                    ## Output Format (JSON)
                    Return ONLY valid JSON:
                    {{
                        "score": 85,
                        "breakdown": {{
                            "seo_technical": 90,
                            "content_quality": 80,
                            "readability": 88,
                            "brand_safety": 95
                        }},
                        "passed": true,
                        "issues": [
                            "Specific issue 1 that needs fixing",
                            "Specific issue 2"
                        ],
                        "suggestions": [
                            "Actionable suggestion 1",
                            "Actionable suggestion 2"
                        ],
                        "highlights": [
                            "What the draft does well 1",
                            "What the draft does well 2"
                        ]
                    }}

                    Set "passed" to true only if score >= 80. Be strict but fair."""

    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    result = route("review", mcfg).complete(
        system=system_prompt,
        user=user_prompt,
        temperature=0.3,
        max_tokens=1500,
        json_mode=True,
        label=f"reviewer_r{round_num}",
    )
    usage = {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost": result.cost,
    }

    try:
        feedback = json.loads(result.text)
    except json.JSONDecodeError:
        log.error("[%s] Reviewer returned invalid JSON (round %d)", merchant_id, round_num)
        feedback = {"score": 0, "passed": False, "issues": ["JSON parse error"], "suggestions": []}

    score = feedback.get("score", 0)
    passed = feedback.get("passed", False)
    log.info("[%s] Reviewer score: %d/100 (passed=%s, round=%d)",
             merchant_id, score, passed, round_num)

    return feedback, usage
