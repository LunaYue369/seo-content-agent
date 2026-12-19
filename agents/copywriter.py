"""Copywriter agent: writes the SEO article as HTML with image placeholders and meta fields, and rewrites it from feedback."""

import json
import logging

import config as cfg
from agents.soul_loader import build_system_prompt
from core import merchant_config
from llm import route

_EXCERPT_SPEC = (
    f"Meta description — MUST be between {cfg.EVAL_EXCERPT_MIN_CHARS} and "
    f"{cfg.EVAL_EXCERPT_MAX_CHARS} characters. Count the characters before you answer; "
    f"shorter or longer will be rejected by an automated check. "
    f"Include the primary keyword and end with a CTA"
)

log = logging.getLogger(__name__)


def _build_image_instructions(image_count: int, mode: str, image_plan: dict | None = None) -> str:
    if mode == "chat" and image_plan:
        lines = [f"- This article has {image_count} image slot(s). Each slot's handling:"]
        for slot, info in image_plan.items():
            ph = f"<!-- BLOG_IMAGE:{slot} -->"
            user_req = info.get("user_request", "")
            req_hint = f'\n      USER REQUEST: "{user_req}" — incorporate this into your image_prompt.' if user_req else ""

            if info["action"] == "raw":
                lines.append(
                    f"  - {ph} — USER PHOTO ({info['original_name']}): "
                    f"User's original photo, used as-is. "
                    f"Write article text that naturally references this real photo. "
                    f"Do NOT write an image_prompt for this slot."
                )
            elif info["action"] == "reference":
                lines.append(
                    f"  - {ph} — REFERENCE ({info['original_name']}): "
                    f"AI will generate a NEW image inspired by user's photo. "
                    f"Write an image_prompt describing the desired new image."
                    f"{req_hint}"
                )
            elif info["action"] == "enhance":
                lines.append(
                    f"  - {ph} — ENHANCE ({info['original_name']}): "
                    f"User's photo will be AI-restyled (same content, new style). "
                    f"Write an image_prompt describing the desired style changes."
                    f"{req_hint}"
                )
            else:
                lines.append(
                    f"  - {ph} — AI GENERATE: "
                    f"Fully AI-generated. Write a detailed image_prompt."
                    f"{req_hint}"
                )
        lines.append(
            "- Distribute placeholders evenly: first near top (after opening), "
            "last near end (before FAQ/CTA), others spaced between sections."
        )
        first_slot = next(iter(image_plan))
        lines.append(f"- The first image (<!-- BLOG_IMAGE:{first_slot} -->) will be the hero/banner, place it prominently.")
        return "\n                    ".join(lines)
    elif mode == "chat":
        placeholders = ", ".join(f"<!-- BLOG_IMAGE:img_{i} -->" for i in range(1, image_count + 1))
        return (
            f"- Include exactly {image_count} image placeholders as HTML comments: {placeholders}\n"
            f"                    - Distribute them evenly throughout the article: first image near the top (after opening), "
            f"last image near the end (before FAQ/CTA), others spaced between sections.\n"
            f"                    - The first image (<!-- BLOG_IMAGE:img_1 -->) will be used as the hero/banner, so place it prominently."
        )
    else:
        return (
            "- Include exactly 3 image placeholders as HTML comments: "
            "<!-- BLOG_IMAGE:hero -->, <!-- BLOG_IMAGE:mid -->, <!-- BLOG_IMAGE:end -->"
        )


def _build_output_format(image_count: int, mode: str, image_plan: dict | None = None) -> str:
    if mode == "chat" and image_plan:
        prompt_slots = [slot for slot, info in image_plan.items() if info["action"] != "raw"]
        all_slots = list(image_plan.keys())

        if prompt_slots:
            prompt_entries = ",\n                            ".join(
                f'"{slot}": "Detailed image prompt — professional, relevant. No text or logos."'
                for slot in prompt_slots
            )
        else:
            prompt_entries = ""

        alt_entries = ",\n                            ".join(
            f'"{slot}": "SEO-optimized alt text — describe the scene, include a keyword"'
            for slot in all_slots
        )

        raw_slots = [slot for slot, info in image_plan.items() if info["action"] == "raw"]
        prompt_note = ""
        if raw_slots and prompt_slots:
            prompt_note = f"\n                    IMPORTANT: Do NOT include image_prompts for {', '.join(raw_slots)} — those are user photos used as-is. Only write prompts for: {', '.join(prompt_slots)}."
        elif raw_slots and not prompt_slots:
            prompt_note = "\n                    IMPORTANT: image_prompts should be an empty object {{}} — all images are user photos."

        return f"""## Output Format (JSON)
                    Return ONLY valid JSON:
                    {{
                        "title": "Final blog title (may refine from brief)",
                        "content_html": "Full article HTML body content",
                        "excerpt": "{_EXCERPT_SPEC}",
                        "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],
                        "seo_slug": "url-friendly-slug-with-primary-keyword",
                        "image_prompts": {{
                            {prompt_entries}
                        }},
                        "image_alts": {{
                            {alt_entries}
                        }}
                    }}{prompt_note}"""
    elif mode == "chat":
        prompt_entries = ",\n                            ".join(
            f'"img_{i}": "Detailed prompt for image {i} — professional, relevant. No text or logos."'
            for i in range(1, image_count + 1)
        )
        alt_entries = ",\n                            ".join(
            f'"img_{i}": "SEO-optimized alt text for image {i} — describe the scene, include a keyword"'
            for i in range(1, image_count + 1)
        )
        return f"""## Output Format (JSON)
                    Return ONLY valid JSON:
                    {{
                        "title": "Final blog title (may refine from brief)",
                        "content_html": "Full article HTML body content",
                        "excerpt": "{_EXCERPT_SPEC}",
                        "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],
                        "seo_slug": "url-friendly-slug-with-primary-keyword",
                        "image_prompts": {{
                            {prompt_entries}
                        }},
                        "image_alts": {{
                            {alt_entries}
                        }}
                    }}"""
    else:
        return ("""## Output Format (JSON)
                    Return ONLY valid JSON:
                    {
                        "title": "Final blog title (may refine from brief)",
                        "content_html": "Full article HTML body content",
                        "excerpt": \"""" + _EXCERPT_SPEC + """\",
                        "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],
                        "seo_slug": "url-friendly-slug-with-primary-keyword",
                        "image_prompts": {
                            "hero": "Detailed prompt for the hero/banner image — professional, high-end, relevant to the topic. No text or logos in the image.",
                            "mid": "Prompt for mid-article image — illustrates a key point. No text or logos.",
                            "end": "Prompt for end-of-article image — reinforces the CTA or conclusion. No text or logos."
                        },
                        "image_alts": {
                            "hero": "SEO-optimized alt text for hero image — describe the scene, include primary keyword naturally",
                            "mid": "SEO-optimized alt text for mid image — describe what is shown, include a relevant keyword",
                            "end": "SEO-optimized alt text for end image — describe the scene, include brand or location keyword"
                        }
                    }""")


def write_blog(
    merchant_id: str,
    topic: dict,
    layout_prompt: str = "",
    research_brief: str = "",
    catalog_brief: str = "",
    image_count: int = 3,
    mode: str = "auto",
    image_plan: dict | None = None,
) -> tuple[dict, dict]:
    """Write a full SEO article for a researched topic (auto mode)."""
    system_prompt = build_system_prompt(merchant_id, "copywriter")

    title = topic.get("title", "Untitled")
    primary_kw = topic.get("primary_keyword", "")
    secondary_kws = topic.get("secondary_keywords", [])
    angle = topic.get("angle", "")
    word_count = topic.get("estimated_word_count", 1200)

    layout_section = f"\n{layout_prompt}\n" if layout_prompt else ""

    research_section = ""
    catalog_section = ""
    if catalog_brief:
        catalog_section = f"""

                    {catalog_brief}
"""

    if research_brief:
        research_section = f"""
                    ## Competitor Research & Market Intelligence
                    The following insights were gathered from top-ranking articles on this topic.
                    Use these data points and perspectives to write a SUPERIOR article — do NOT copy, but incorporate the facts and fill the gaps.

                    {research_brief}
                    """

    user_prompt = f"""Write a complete SEO blog post based on the following brief.

                    ## Topic Brief
                    - **Title:** {title}
                    - **Primary Keyword:** {primary_kw}
                    - **Secondary Keywords:** {', '.join(secondary_kws)}
                    - **Angle:** {angle}
                    - **Target Word Count:** {word_count} words (range: {word_count - 200} to {word_count + 300})
                    {layout_section}{research_section}{catalog_section}
                    ## Language Requirement
                    The entire blog post MUST be written in English. All content — title, body, excerpt, tags, slug — must be in English regardless of the input language.

                    ## SEO Requirements (CRITICAL — follow ALL rules)
                    1. **H1 = title only** — The H1 is in the template. Do NOT include any <h1> in your content.
                    2. **Primary keyword in first 100 words** — MUST appear naturally in the opening paragraph.
                    3. **H2 headings with keywords** — Every <h2> MUST contain a secondary keyword or long-tail phrase. Aim for 4-7 H2 sections.
                    4. **H3 for sub-sections** — Nest under H2. Never skip heading levels.
                    5. **Secondary keywords** — Each secondary keyword MUST appear at least once naturally in the article body.
                    6. **Meta description (excerpt)** — MUST be 150-160 characters, include the primary keyword, and end with a CTA.
                    7. **Internal links** — Include 3-5 links to the business website (services, about, contact pages). Use keyword-rich anchor text.
                    8. **External links** — Include 1-2 links to authoritative external sources (industry organizations, manufacturers, government sites).
                    9. **Image alt text** — Write descriptive alt text that naturally includes a keyword for each image placeholder.
                    10. **No emoji** — Do NOT use any emoji or Unicode icons (e.g. 🛡️ 💰 ✅ 🔧) anywhere in the content. They break rendering. Plain text only.

                    ## FAQ Section (REQUIRED)
                    Every article MUST end with a FAQ section BEFORE the CTA. Use this exact HTML:
                    ```
                    <div class="faq-section">
                      <h2>Frequently Asked Questions</h2>
                      <div class="faq-item"><h3>Question?</h3><p>Answer.</p></div>
                      <!-- 3-5 Q&A pairs total -->
                    </div>
                    ```
                    - Questions should match "People Also Ask" style queries related to the topic
                    - Answers should be concise (2-3 sentences) and directly answer the question

                    ## Content Quality Requirements
                    1. **Expert Depth** — Write as an industry authority with specific details, numbers, and actionable advice
                    2. **Scannable Structure** — Short paragraphs (2-3 sentences max), bullet lists, numbered steps
                    3. **Engaging Opening** — Hook the reader in the first 2 sentences with a relatable scenario or surprising fact
                    4. **Strong CTA** — End with a clear call-to-action that drives readers to contact the business (AFTER the FAQ)
                    5. **No Fluff** — Every paragraph must provide value; cut generic filler

                    ## HTML Format
                    - Use semantic HTML: <h2>, <h3>, <p>, <ul>, <ol>, <blockquote>
                    - Add CSS classes for styling: "blog-section", "blog-highlight", "blog-cta", "faq-section", "faq-item"
                    {_build_image_instructions(image_count, mode, image_plan)}
                    - CRITICAL: Image placeholders MUST be the exact HTML comments specified above. Do NOT write <img> tags, do NOT invent image URLs like /images/xxx.jpg. The image system replaces these comment placeholders with real images later. Any <img> tag you write will show as a broken image.
                    - Do NOT include <html>, <head>, <body>, or <h1> tags — only the article body content
                    - ABSOLUTELY NO emoji, icons, or special Unicode characters anywhere in the HTML — not in headings, not in paragraphs, not in lists. Use plain ASCII text only. Emoji will break rendering.
                    - Use <hr> between major sections
                    - Article structure order: Opening → Sections → FAQ → CTA

                    {_build_output_format(image_count, mode, image_plan)}"""

    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    result = route("write", mcfg).complete(
        system=system_prompt,
        user=user_prompt,
        temperature=0.7,
        max_tokens=8000,
        json_mode=True,
        label="copywriter",
    )
    usage = {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost": result.cost,
    }

    try:
        blog_data = json.loads(result.text)
    except json.JSONDecodeError:
        log.error("[%s] Copywriter returned invalid JSON: %s",
                  merchant_id, result.text[:200])
        blog_data = {
            "title": title,
            "content_html": "<p>Generation failed. Please retry.</p>",
            "excerpt": "",
            "tags": [],
            "seo_slug": "error",
            "image_prompts": {"hero": "", "mid": "", "end": ""},
        }

    word_count_actual = len(blog_data.get("content_html", "").split())
    log.info("[%s] Copywriter done: '%s' (~%d words)",
             merchant_id, blog_data.get("title", ""), word_count_actual)

    return blog_data, usage


def write_chat_blog(
    merchant_id: str,
    creative_brief: dict,
    image_plan: dict,
    topic: dict,
    layout_prompt: str = "",
    research_brief: str = "",
    catalog_brief: str = "",
) -> tuple[dict, dict]:
    """Write an article from the creative brief gathered in a conversation (chat mode)."""
    system_prompt = build_system_prompt(merchant_id, "copywriter")

    title = topic.get("title", "Untitled")
    primary_kw = topic.get("primary_keyword", "")
    secondary_kws = topic.get("secondary_keywords", [])
    angle = topic.get("angle", "")
    word_count = topic.get("estimated_word_count", 1200)
    image_count = len(image_plan)

    brief_sections = []

    content_structure = creative_brief.get("content_structure", [])
    if content_structure:
        struct_lines = ["## Content Structure (FOLLOW THIS ORDER — user's specific requirements)"]
        for i, sec in enumerate(content_structure, 1):
            section_name = sec.get("section", f"Section {i}")
            requirement = sec.get("requirement", "")
            image_slot = sec.get("image", "")
            user_text = sec.get("user_text", "")
            line = f"{i}. **{section_name}**"
            if requirement:
                line += f": {requirement}"
            if image_slot:
                line += f" [Place <!-- BLOG_IMAGE:{image_slot} --> in this section]"
            if user_text:
                line += f'\n   USER-PROVIDED TEXT (must include): "{user_text}"'
            struct_lines.append(line)
        brief_sections.append("\n".join(struct_lines))

    user_texts = creative_brief.get("user_provided_text", {})
    if user_texts:
        text_lines = ["## User-Provided Content (MUST incorporate into the article — do not discard)"]
        for label, text in user_texts.items():
            text_lines.append(f'- **{label}**: "{text}"')
        brief_sections.append("\n".join(text_lines))

    tone = creative_brief.get("tone", "")
    target_audience = creative_brief.get("target_audience", "")
    special = creative_brief.get("special_requests", "")

    style_lines = []
    if tone:
        style_lines.append(f"- **Tone**: {tone}")
    if target_audience:
        style_lines.append(f"- **Target Audience**: {target_audience}")
    if special:
        style_lines.append(f"- **Special Requests**: {special}")
    if style_lines:
        brief_sections.append("## Writing Style & Requirements\n" + "\n".join(style_lines))

    creative_brief_text = "\n\n".join(brief_sections) if brief_sections else ""

    layout_section = f"\n{layout_prompt}\n" if layout_prompt else ""

    research_section = ""
    catalog_section = ""
    if catalog_brief:
        catalog_section = f"""

                    {catalog_brief}
"""

    if research_brief:
        research_section = f"""
                    ## Competitor Research & Market Intelligence
                    Use these data points to write a SUPERIOR article — do NOT copy, but incorporate the facts.

                    {research_brief}
                    """

    image_instructions = _build_image_instructions(image_count, "chat", image_plan)
    output_format = _build_output_format(image_count, "chat", image_plan)

    user_prompt = f"""Write a highly customized SEO blog post following the user's creative brief below.
The user has provided specific requirements through a multi-turn conversation — follow them precisely.

                    ## Topic & SEO Brief
                    - **Topic:** {title}
                    - **Primary Keyword:** {primary_kw}
                    - **Secondary Keywords:** {', '.join(secondary_kws)}
                    - **Angle:** {angle}
                    - **Target Word Count:** {word_count} words (range: {word_count - 200} to {word_count + 300})

                    {creative_brief_text}
                    {layout_section}{research_section}{catalog_section}
                    ## Language Requirement
                    The entire blog post MUST be written in English. All content — title, body, excerpt, tags, slug — must be in English regardless of the input language.

                    ## SEO Requirements (CRITICAL — follow ALL rules)
                    1. **H1 = title only** — The H1 is in the template. Do NOT include any <h1> in your content.
                    2. **Primary keyword in first 100 words** — MUST appear naturally in the opening paragraph.
                    3. **H2 headings with keywords** — Every <h2> MUST contain a secondary keyword or long-tail phrase. Aim for 4-7 H2 sections.
                    4. **H3 for sub-sections** — Nest under H2. Never skip heading levels.
                    5. **Secondary keywords** — Each secondary keyword MUST appear at least once naturally in the article body.
                    6. **Meta description (excerpt)** — MUST be 150-160 characters, include the primary keyword, and end with a CTA.
                    7. **Internal links** — Include 3-5 links to the business website (services, about, contact pages). Use keyword-rich anchor text.
                    8. **External links** — Include 1-2 links to authoritative external sources (industry organizations, manufacturers, government sites).
                    9. **Image alt text** — Write descriptive alt text that naturally includes a keyword for each image placeholder.
                    10. **No emoji** — Do NOT use any emoji or Unicode icons anywhere. Plain text only.

                    ## FAQ Section (REQUIRED)
                    Every article MUST end with a FAQ section BEFORE the CTA. Use this exact HTML:
                    ```
                    <div class="faq-section">
                      <h2>Frequently Asked Questions</h2>
                      <div class="faq-item"><h3>Question?</h3><p>Answer.</p></div>
                    </div>
                    ```

                    ## Content Quality Requirements
                    1. **Follow the creative brief** — If the user specified a content structure, follow it. If not, create a logical structure.
                    2. **Include user's text** — Any text the user provided MUST appear naturally in the article (may be lightly edited for flow).
                    3. **Expert Depth** — Write as an industry authority with specific details, numbers, and actionable advice.
                    4. **Scannable Structure** — Short paragraphs (2-3 sentences max), bullet lists, numbered steps.
                    5. **Strong CTA** — End with a clear call-to-action.
                    6. **No Fluff** — Every paragraph must provide value.

                    ## HTML Format
                    - Use semantic HTML: <h2>, <h3>, <p>, <ul>, <ol>, <blockquote>
                    - Add CSS classes: "blog-section", "blog-highlight", "blog-cta", "faq-section", "faq-item"
                    {image_instructions}
                    - CRITICAL: Image placeholders MUST be the exact HTML comments specified above. Do NOT write <img> tags.
                    - Do NOT include <html>, <head>, <body>, or <h1> tags — only the article body content
                    - ABSOLUTELY NO emoji or special Unicode characters anywhere in the HTML.
                    - Use <hr> between major sections
                    - Article structure order: Opening → Sections → FAQ → CTA

                    {output_format}"""

    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    result = route("write", mcfg).complete(
        system=system_prompt,
        user=user_prompt,
        temperature=0.7,
        max_tokens=8000,
        json_mode=True,
        label="copywriter_chat",
    )
    usage = {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost": result.cost,
    }

    try:
        blog_data = json.loads(result.text)
    except json.JSONDecodeError:
        log.error("[%s] Chat Copywriter returned invalid JSON: %s",
                  merchant_id, result.text[:200])
        blog_data = {
            "title": title,
            "content_html": "<p>Generation failed. Please retry.</p>",
            "excerpt": "",
            "tags": [],
            "seo_slug": "error",
            "image_prompts": {},
            "image_alts": {},
        }

    word_count_actual = len(blog_data.get("content_html", "").split())
    log.info("[%s] Chat Copywriter done: '%s' (~%d words, %d images)",
             merchant_id, blog_data.get("title", ""), word_count_actual, image_count)

    return blog_data, usage


def rewrite_blog(
    merchant_id: str,
    blog_data: dict,
    feedback: dict,
    round_num: int,
    mode: str = "auto",
    image_count: int = 3,
) -> tuple[dict, dict]:
    """Rewrite a draft from the reviewer's and the deterministic checks' feedback."""
    system_prompt = build_system_prompt(merchant_id, "copywriter")

    issues_text = "\n".join(f"- {i}" for i in feedback.get("issues", []))
    suggestions_text = "\n".join(f"- {s}" for s in feedback.get("suggestions", []))

    urgency = {
        1: "First revision. Fix all listed issues carefully.",
        2: "SECOND revision — previous fixes were insufficient. Be more aggressive.",
        3: "FINAL attempt. Make radical changes to address every single issue.",
    }.get(round_num, "Fix all issues.")

    if mode == "chat":
        placeholder_rule = f"3. Keep image placeholders (<!-- BLOG_IMAGE:img_1 --> through <!-- BLOG_IMAGE:img_{image_count} -->)"
        existing_prompt_slots = list(blog_data.get("image_prompts", {}).keys())
        if existing_prompt_slots:
            prompt_entries = ", ".join(f'"{s}": "..."' for s in existing_prompt_slots)
        else:
            prompt_entries = ", ".join(f'"img_{i}": "..."' for i in range(1, image_count + 1))
        output_format = f'{{{prompt_entries}}}'
    else:
        placeholder_rule = "3. Keep image placeholders (<!-- BLOG_IMAGE:hero -->, <!-- BLOG_IMAGE:mid -->, <!-- BLOG_IMAGE:end -->)"
        output_format = '{"hero": "...", "mid": "...", "end": "..."}'

    user_prompt = f"""## REWRITE REQUEST (Round {round_num})

{urgency}

## Current Draft Title
{blog_data.get('title', '')}

## Current Content
{blog_data.get('content_html', '')}

## Reviewer Score: {feedback.get('score', 0)}/100

## Issues Found
{issues_text}

## Suggestions
{suggestions_text}

## Rewrite Rules
1. Keep the same TOPIC — fix the execution
2. Maintain all SEO keywords from the original
{placeholder_rule}
4. Improve the specific areas flagged by the reviewer
5. Maintain or improve word count

## Output Format (JSON)
Return the same JSON structure as the original:
{{
    "title": "...",
    "content_html": "...",
    "excerpt": "{_EXCERPT_SPEC}",
    "tags": [...],
    "seo_slug": "...",
    "image_prompts": {output_format}
}}"""

    mcfg = merchant_config.get_merchant(merchant_id) or {"merchant_id": merchant_id}
    result = route("rewrite", mcfg).complete(
        system=system_prompt,
        user=user_prompt,
        temperature=0.75,
        max_tokens=8000,
        json_mode=True,
        label=f"copywriter_rewrite_r{round_num}",
    )
    usage = {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost": result.cost,
    }

    try:
        revised = json.loads(result.text)
    except json.JSONDecodeError:
        log.error("[%s] Copywriter rewrite returned invalid JSON (round %d)", merchant_id, round_num)
        revised = blog_data

    log.info("[%s] Copywriter rewrite done (round %d): '%s'",
             merchant_id, round_num, revised.get("title", ""))

    return revised, usage
