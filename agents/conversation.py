"""Chat layer: one model call per user message that reads intent, extracts blog parameters and decides whether generation can start."""

import json
import logging
import re
from pathlib import Path

from agents.soul_loader import build_system_prompt, get_soul
from core import session
from core.session import CONFIRMING, GENERATING
from core.i18n import resolve_language
from llm import route

log = logging.getLogger(__name__)


def _build_extraction_instruction(store_name: str, merchant_id: str) -> str:
    return f"""
## Communication Rules
- CRITICAL: Your "reply" MUST be in the SAME language the user is using. If the user writes in Chinese, reply in Chinese. If in English, reply in English. Match their language exactly.
- CRITICAL: All values in "params", "creative_brief", and "user_image_requests" MUST be in English (these are internal data for the pipeline)
- The blog article itself is always generated in English for an English-speaking audience
- If the user speaks Chinese, translate their intent into English for params/brief/requests, but keep your "reply" in Chinese

## Reply Formatting (Slack mrkdwn — NOT standard Markdown)
- CRITICAL: Slack bold is *single asterisk* like *this*, NOT **double asterisk**
- CRITICAL: Slack italic is _underscore_ like _this_, NOT *single asterisk*
- Use emoji at the start of each section/paragraph as visual dividers
- Use *bold* (single asterisk) for key terms and section headers
- Use bullet points for lists (suggestions, options, confirmations)
- Use `backticks` for file names, keywords, and technical terms
- Keep each paragraph short (2-3 sentences max), add line breaks between sections
- When confirming before generation (ready=true), format as a structured summary:
  :memo: *Topic:* ...
  :dart: *Keyword:* ...
  :pencil: *Angle:* ...
  :frame_with_picture: *Images:* (list each image with its mode)
  :bulb: *Style:* ...
- When asking questions, present options as a numbered or bulleted list with emoji

## JSON Response Format

You must reply in JSON format:
{{
  "ready": true/false,

  "reply": "your reply to the user",

  "params": {{
    // -- Core SEO parameters (extracted turn by turn; only non-empty values overwrite, "__clear__" deletes a field) --

    "topic": "",              // blog topic
                              //   e.g. "E-Bike Tune-Up Guide for Daily Commuters"
    "primary_keyword": "",    // primary SEO keyword
                              //   e.g. "e-bike tune-up Boulder"
    "secondary_keywords": [], // secondary keywords (3-5)
                              //   e.g. ["e-bike maintenance cost", "bike brake service"]
    "angle": "",              // the angle of the article
                              //   e.g. "What a tune-up costs versus what skipping one costs"
    "word_count": 1200,       // target length in words (default 1200, range 800-2000)
    "style": "",              // writing style
                              //   e.g. "authoritative expert guide" / "friendly how-to"

    // -- Image parameters --
    // Slots are numbered: img_1, img_2, ..., img_N
    "image_count": 3,         // total images (default 3, range 1-10)
    "image_mode": "",         // "generate" = all AI | "user" = all uploaded | "mixed" = both
    "image_assignments": {{}}, // mixed mode: which slot uses which uploaded image
                              //   e.g. {{"img_1": 1, "img_3": 2}}
    "generate_slots": [],     // mixed mode: which slots are AI-generated
                              //   e.g. ["img_2", "img_4"]
    "per_image_modes": [],    // how each uploaded image is used: "raw" / "enhance" / "reference"
                              //   length = number of uploaded images, default all "raw"

    // -- Modification parameters (only when a draft exists and the user asks for changes) --
    "modify_scope": {{}},      // what to change: {{"title": true, "content": true, "images": "keep"/"all"/[...]}}
    "modify_feedback": ""     // the user's change request, in their words
  }},

  "creative_brief": {{
    // The brief distilled from the whole conversation. It must be complete when ready=true.
    // It is the script the copywriter follows: every content requirement the user stated must appear here.

    "content_structure": [
      // The article structure the user asked for, in order.
      // Each section may carry: a requirement, an image slot, text the user provided (user_text).
      // Example:
      // {{"section": "Opening Hook", "requirement": "Start with a surprising stat about worn brake pads"}},
      // {{"section": "Price Comparison Table", "requirement": "Compare basic, standard and full tune-ups", "user_text": "Basic $89, full overhaul $249"}},
      // {{"section": "What We Check", "requirement": "Step-by-step with photos", "image": "img_2"}},
      // {{"section": "Results Gallery", "requirement": "Before/after showcase", "image": "img_3"}},
      // {{"section": "FAQ", "requirement": "Must include a warranty question"}},
      // {{"section": "CTA", "requirement": "Emphasize the free safety check"}}
    ],

    "user_provided_text": {{
      // Raw text, data or quotes the user gave in the conversation; the copywriter must work them in.
      // Keys are free-form; values are the user's words (translated into English).
      // Example:
      // "price_data": "Basic tune-up $89, full overhaul $249, e-bike diagnostics $60",
      // "testimonial": "We are the only shop in town with two certified e-bike technicians",
      // "opening_line": "Your commute deserves brakes you can trust"
    }},

    "tone": "",
    // The tone the user asked for.
    // Example: "professional but approachable, industry expert voice"
    // If the user gave none, recommend one that fits the merchant.

    "target_audience": "",
    // Who the article is for.
    // Example: "daily bike commuters, 25-45, ride year-round"

    "special_requests": ""
    // Anything else the user asked for that fits none of the fields above.
    // Example: "mention that labor is guaranteed for 90 days, add an internal link to /services/tune-up/"
  }},

  "user_image_requests": {{
    // The user's description of each image that needs AI work.
    // key = slot name (img_1, img_2, ...)
    // value = what the user asked for (translated into English)
    // Fill in only the non-"raw" slots (raw = the uploaded image is used as is and needs no description).
    //
    // Example:
    // "img_2": "A mechanic truing a wheel in a bright workshop, warm morning light, shallow depth of field",
    // "img_3": "Enhance the photo to look more professional and magazine-quality, cinematic color grading",
    // "img_4": "Clean minimalist price comparison infographic, white background, green accent colors"
    //
    // If the user said nothing specific about an AI image, leave it out (the copywriter decides from context).
  }}
}}

## Rules for ready=true

### Required (ask a follow-up if any is missing):
1. **topic**: a specific blog topic (a bare word such as "brakes" is too vague; it needs a direction)
2. **primary_keyword**: the primary SEO keyword
3. **angle**: a concrete angle

### Exceptions (all three are not required when):
- The user explicitly says "start" / "go ahead" / "generate" (in any language): fill the gaps with defaults from the merchant knowledge
- The user asks to change an existing draft (modify_scope): set ready=true right away

### Follow-up strategy:
- Topic or angle missing: suggest 2-3 concrete directions based on the merchant's business (not a fixed list; derive them from the conversation)
- Keyword missing: recommend the best SEO keyword set for the topic
- Image use unclear: confirm briefly, for example "How should I use your 3 images: as they are, or with AI processing?"
- If the user's intent is clear, do not over-ask. Move to generation quickly.

### Filling in creative_brief:
- ready=false: creative_brief may be empty {{}} or hold only what is settled
- ready=true: build the complete creative_brief from the whole conversation
- Every content requirement the user mentioned (subheadings, paragraph requirements, data, quotes) must appear in content_structure or user_provided_text
- If the user gave no detailed structure, recommend a sensible one from the merchant's business, the topic and the angle

## Image Rules

### Detecting the image mode:
- N images uploaded, nothing said about them: image_mode="user", image_count=N, assigned in order
- Images uploaded and called "a reference": per_image_modes=["reference", ...]
- Images uploaded with "enhance" / "touch up": per_image_modes=["enhance", ...]
- 2 uploaded plus "generate 3 more with AI": image_mode="mixed", image_count=5
- Nothing uploaded and no count given: image_mode="generate", image_count=3

### Filling in user_image_requests:
- Only non-raw images (a raw image needs no description)
- If the user described an image ("the second one should be a rider at sunset"), extract it and translate it into English
- If the user said "enhance the third one" with no detail, it may be left out (the copywriter decides)
- For pure AI slots, record the user's wishes too if they stated any

### Acknowledging images:
- When new images arrive, confirm their numbers: "Got 3 images (Image 1, 2, 3)."
- On later uploads: "Got Image 4, 4 in total now."

## Modification Rules (when a draft exists)
- Title only: modify_scope={{"title": true, "content": false, "images": "keep"}}
- Content only: modify_scope={{"title": false, "content": true, "images": "keep"}}
- Specific images: modify_scope={{..., "images": [{{"slot": "img_2", "action": "regenerate"}}]}}
- Replace with an upload: modify_scope={{..., "images": [{{"slot": "img_3", "action": "replace", "image_num": 2}}]}}
- Start over: leave modify_scope empty
- A modification sets ready=true right away

"""


def chat_and_maybe_generate(sess: dict, user_text: str, say, client, merchant_id: str, merchant_cfg: dict):
    """Handle one chat turn: update the session from the model's answer and start the pipeline when it is ready."""
    thread_ts = sess["thread_ts"]
    key = sess["key"]
    store_name = merchant_cfg.get("store_name", merchant_id)

    if user_text:
        sess["language"] = resolve_language(sess.get("language", "en"), user_text)
    lang = sess.get("language", "en")

    assistant_soul = get_soul(merchant_id, "assistant")
    if assistant_soul:
        system_prompt = build_system_prompt(merchant_id, "assistant")
    else:
        from agents.soul_loader import get_shared
        system_prompt = get_shared(merchant_id)

    system_prompt += "\n\n" + _build_extraction_instruction(store_name, merchant_id)

    messages = [{"role": "system", "content": system_prompt}]

    if sess["user_images"]:
        img_lines = [f"[User has uploaded {len(sess['user_images'])} image(s):]"]
        for i, img_path in enumerate(sess["user_images"], 1):
            fname = Path(img_path).name
            parts = fname.split("_", 2)
            original_name = parts[2] if len(parts) >= 3 else fname
            img_lines.append(f"  Image {i}: {original_name}")
        img_lines.append("[When referring to images, always use 'Image N (filename)' format, e.g. 'Image 1 (car_front.jpg)']")
        messages.append({"role": "system", "content": "\n".join(img_lines)})

    if sess["draft"]:
        draft_note = _format_draft_context(sess["draft"])
        messages.append({"role": "system", "content": draft_note})

    for msg in sess["messages"]:
        messages.append({"role": msg["role"], "content": msg["content"]})

    try:
        llm_result = route("chat", merchant_cfg).complete_messages(
            messages=messages,
            temperature=0.4,
            max_tokens=3000,
            json_mode=True,
            label="conversation",
        )
    except Exception as e:
        log.error("conversation call failed: %s", e)
        fallback_reply = "Sorry, I encountered an error. Please try again."
        say(text=fallback_reply, thread_ts=thread_ts)
        session.add_message(key, "assistant", fallback_reply)
        return

    session.add_usage(key, llm_result.prompt_tokens, llm_result.completion_tokens, llm_result.cost)

    raw = llm_result.text
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        log.error("conversation returned invalid JSON: %s", raw[:200])
        fallback_reply = "Sorry, I had trouble understanding. Could you rephrase?"
        say(text=fallback_reply, thread_ts=thread_ts)
        session.add_message(key, "assistant", fallback_reply)
        return

    if not isinstance(parsed, dict):
        log.error("conversation returned JSON that is not an object: %s", raw[:200])
        fallback_reply = "Sorry, I had trouble understanding. Could you rephrase?"
        say(text=fallback_reply, thread_ts=thread_ts)
        session.add_message(key, "assistant", fallback_reply)
        return

    reply = (parsed.get("reply") or "").strip()
    ready = parsed.get("ready", False)
    params = parsed.get("params") or {}
    creative_brief = parsed.get("creative_brief") or {}
    user_image_requests = parsed.get("user_image_requests") or {}

    if not reply:
        log.warning("conversation returned an empty reply, raw: %s", raw[:300])
        reply = "Could you tell me more about what you'd like the blog post to cover?"

    reply = re.sub(r'\*\*(.+?)\*\*', r'*\1*', reply)

    if isinstance(params, dict):
        _merge_params(sess, params)
    elif params:
        log.warning("conversation params is not an object, ignored: %r", params)

    if isinstance(creative_brief, dict) and creative_brief:
        if ready:
            sess["creative_brief"] = creative_brief
        else:
            for k, v in creative_brief.items():
                if v:
                    sess["creative_brief"][k] = v

    if isinstance(user_image_requests, dict) and user_image_requests:
        for slot, desc in user_image_requests.items():
            if isinstance(desc, str) and desc.strip():
                sess["user_image_requests"][slot] = desc.strip()

    session.persist()

    session.add_message(key, "assistant", reply)

    if ready:
        session.update_stage(key, CONFIRMING)

        from slack_ui.blocks import build_confirm_blocks
        blocks = build_confirm_blocks(reply, lang=lang)
        say(text=reply, blocks=blocks, thread_ts=thread_ts)
    else:
        say(text=reply, thread_ts=thread_ts)


def _merge_params(sess: dict, new_params: dict):
    existing = sess["params"]
    for key, value in new_params.items():
        if value == "__clear__":
            existing.pop(key, None)
        elif isinstance(value, bool) and value:
            existing[key] = value
        elif isinstance(value, int) and value > 0:
            existing[key] = value
        elif isinstance(value, str) and value.strip():
            existing[key] = value
        elif isinstance(value, list) and len(value) > 0:
            existing[key] = value
        elif isinstance(value, dict) and len(value) > 0:
            existing[key] = value


def _format_draft_context(draft: dict) -> str:
    result = draft.get("result", {})
    if not result:
        return ""

    parts = ["[Current draft (user may request modifications):]"]

    blog_data = result.get("blog_data", {})
    if blog_data:
        if blog_data.get("title"):
            parts.append(f"[Title]: {blog_data['title']}")
        if blog_data.get("excerpt"):
            parts.append(f"[Excerpt]: {blog_data['excerpt']}")
        if blog_data.get("content_html"):
            content_preview = blog_data["content_html"][:500].replace("<", "&lt;")
            parts.append(f"[Content preview]: {content_preview}...")
        if blog_data.get("tags"):
            parts.append(f"[Tags]: {' '.join('#' + t for t in blog_data['tags'])}")

    score = result.get("review_score", 0)
    if score:
        parts.append(f"[Review Score]: {score}/100")

    preview_url = result.get("preview_url", "")
    if preview_url:
        parts.append(f"[Preview]: {preview_url}")

    return "\n".join(parts)
