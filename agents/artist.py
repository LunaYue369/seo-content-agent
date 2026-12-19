"""Image prompt agent: turns the copywriter's short image descriptions into full image-generation prompts."""

import json
import logging

from agents.soul_loader import build_system_prompt
from core import merchant_config
from llm import route

log = logging.getLogger(__name__)


def enhance_image_prompts(
    merchant_id: str,
    image_prompts: dict[str, str],
    blog_title: str,
    blog_excerpt: str,
) -> tuple[dict[str, str], dict]:
    """Rewrite each slot's image description into a detailed generation prompt."""
    system_prompt = build_system_prompt(merchant_id, "artist")

    prompt_lines = []
    for slot, prompt in image_prompts.items():
        label = {"hero": "Hero (banner)", "mid": "Mid-article", "end": "End-article (CTA)"}.get(slot, f"Image {slot}")
        prompt_lines.append(f"- **{label}:** {prompt or 'No prompt provided'}")
    prompts_text = "\n                    ".join(prompt_lines)

    output_keys = ", ".join(f'"{k}": "Enhanced prompt..."' for k in image_prompts.keys())

    user_prompt = f"""Enhance the following image prompts for a professional business blog.

                    ## Blog Context
                    - **Title:** {blog_title}
                    - **Summary:** {blog_excerpt}

                    ## Original Image Prompts (from copywriter)
                    {prompts_text}

                    ## Enhancement Requirements
                    1. Each prompt should be 80-150 words, highly detailed
                    2. Style: Professional, high-end, corporate-quality photography or 3D rendering
                    3. Include specific details: lighting, composition, color palette, perspective, texture
                    4. NO text, logos, watermarks, or brand names in the image
                    5. The first image should be the most visually striking — wide composition (16:9 friendly)
                    6. Middle images should illustrate specific concepts from the article
                    7. The last image should evoke trust and professionalism (supports CTA)

                    ## Output Format (JSON)
                    Return ONLY valid JSON with these exact keys:
                    {{{output_keys}}}"""

    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    result = route("artist", mcfg).complete(
        system=system_prompt,
        user=user_prompt,
        temperature=0.6,
        max_tokens=1200,
        json_mode=True,
        label="artist",
    )
    usage = {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost": result.cost,
    }

    try:
        enhanced = json.loads(result.text)
    except json.JSONDecodeError:
        log.error("[%s] Artist returned invalid JSON", merchant_id)
        enhanced = image_prompts

    slot_lengths = ", ".join(f"{k}={len(v)} chars" for k, v in enhanced.items())
    log.info("[%s] Artist prompts enhanced: %s", merchant_id, slot_lengths)

    return enhanced, usage
