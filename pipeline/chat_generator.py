"""Chat mode pipeline: generates an article from the parameters and creative brief gathered in a conversation, including user images and partial edits."""

import logging
import shutil
import time
import uuid
from pathlib import Path

import config as cfg
from agents.copywriter import write_chat_blog, rewrite_blog
from agents.artist import enhance_image_prompts
from core import session
from core.session import REVIEWING
from core.i18n import t
from pipeline.preview_server import render_blog_html
from eval.deterministic import check_seo
from eval.repair import repair_all
from retrieval.catalog import build_catalog_brief, load_catalog
from pipeline.review_loop import run_review_loop
from pipeline.web_researcher import research_topic
from services.template_selector import pick_template_and_layout
from services.seedream_client import SeedreamClient
from services.usage_tracker import record_usage, format_usage_report, save_to_disk, set_current_session
from slack_ui.blocks import build_chat_progress_blocks
from store.blog_store import save_draft

log = logging.getLogger(__name__)


def run_chat_pipeline(
    sess: dict,
    merchant_id: str,
    merchant_cfg: dict,
    say,
    client,
):
    """Run the chat pipeline for one session: write or modify, review, images, render, post the result."""
    thread_ts = sess["thread_ts"]
    channel = sess["channel"]
    key = sess["key"]
    params = sess["params"]
    user_images = sess["user_images"]
    creative_brief = sess.get("creative_brief", {})
    user_image_requests = sess.get("user_image_requests", {})
    store_name = merchant_cfg.get("store_name", merchant_id)
    lang = sess.get("language", "en")

    session_id = f"chat_{merchant_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    set_current_session(session_id)

    output_dir = Path(merchant_cfg.get("output_dir", str(cfg.OUTPUT_DIR / merchant_id)))
    output_dir.mkdir(parents=True, exist_ok=True)

    _t_start = time.time()

    _progress_ts = None
    _fallback_text = t("generating_for", lang, name=store_name)

    def _progress(stage_key: str, extra: str = ""):
        nonlocal _progress_ts
        blocks = build_chat_progress_blocks(store_name, stage_key, extra, lang=lang)
        try:
            if _progress_ts is None:
                resp = client.chat_postMessage(
                    channel=channel, thread_ts=thread_ts,
                    text=_fallback_text,
                    blocks=blocks,
                )
                _progress_ts = resp["ts"]
            else:
                client.chat_update(
                    channel=channel, ts=_progress_ts,
                    text=_fallback_text,
                    blocks=blocks,
                )
        except Exception:
            pass

    try:
        modify_scope = params.get("modify_scope", {})
        modify_feedback = params.get("modify_feedback", "")

        if modify_scope and not sess["draft"]:
            log.warning("[%s][chat] modification requested but there is no draft, generating normally", merchant_id)
            say(text=t("no_draft_to_modify", lang),
                thread_ts=thread_ts)
            params.pop("modify_scope", None)
            params.pop("modify_feedback", None)
            modify_scope = {}

        is_modification = bool(modify_scope) and bool(modify_feedback) and bool(sess["draft"])

        if is_modification:
            _run_modification(
                sess, params, merchant_id, merchant_cfg,
                session_id, output_dir, say, client, thread_ts, channel,
            )
            return

        _progress("template")
        style_choice = pick_template_and_layout(merchant_id, merchant_cfg=merchant_cfg)
        log.info("[%s][chat] style: template=%s layout=%s",
                 merchant_id, style_choice["template_name"], style_choice["layout_label"])

        _progress("web")
        topic = _build_topic_from_params(params)
        research_brief = research_topic(merchant_id, topic)
        if research_brief:
            log.info("[%s][chat] competitor research done: %d chars", merchant_id, len(research_brief))

        image_count = params.get("image_count", 0)
        if not image_count:
            image_count = len(user_images) if user_images else 3
        if not user_images:
            image_count = max(image_count, 3)
        else:
            image_count = max(image_count, 1)

        image_plan = _build_image_plan(params, user_images, image_count, user_image_requests)

        _progress("write")
        log.info("[%s][chat] Chat Copywriter writing: %s (image_count=%d, brief_sections=%d)",
                 merchant_id, topic.get("title", ""), image_count,
                 len(creative_brief.get("content_structure", [])))
        blog_data, _ = write_chat_blog(
            merchant_id,
            creative_brief=creative_brief,
            image_plan=image_plan,
            topic=topic,
            layout_prompt=style_choice["layout_prompt"],
            research_brief=research_brief or "",
            catalog_brief=build_catalog_brief(topic, load_catalog(merchant_id)),
        )
        log.info("[%s][chat] Chat Copywriter done: '%s'", merchant_id, blog_data.get("title", ""))

        review_score, review_rounds, seo_report = run_review_loop(
            merchant_id, blog_data, topic,
            merchant_cfg=merchant_cfg,
            mode="chat", image_count=image_count,
            progress_cb=_progress,
        )

        _progress("image", f"{image_count} images")
        image_paths = _execute_image_plan(
            image_plan, blog_data,
            merchant_id, session_id, output_dir,
        )

        _progress("render")
        timestamp = int(time.time())
        filename = f"{merchant_id}_chat_{timestamp}_{uuid.uuid4().hex[:4]}.html"
        output_path = output_dir / filename

        preview_url = render_blog_html(
            blog_data=blog_data,
            image_paths=image_paths,
            merchant_cfg=merchant_cfg,
            output_path=output_path,
            template_file=style_choice["template_file"],
        )

        save_draft(
            merchant_id=merchant_id,
            title=blog_data.get("title", "Untitled"),
            filename=filename,
            preview_url=preview_url,
            blog_data=blog_data,
            review_score=review_score,
            session_id=session_id,
            image_paths={slot: str(p) for slot, p in image_paths.items()},
        )

        usage_report = format_usage_report(session_id)
        total_seconds = int(time.time() - _t_start)
        gen_time = f"{total_seconds // 60}m {total_seconds % 60}s" if total_seconds >= 60 else f"{total_seconds}s"

        result = {
            "success": True,
            "title": blog_data.get("title", "Untitled"),
            "preview_url": preview_url,
            "blog_data": blog_data,
            "image_paths": {slot: str(p) for slot, p in image_paths.items()},
            "review_score": review_score,
            "review_rounds": review_rounds,
            "seo_checks": {
                "hard_ok": seo_report.hard_ok,
                "passed": seo_report.passed_checks,
                "hard_failures": seo_report.hard_failures,
                "soft_failures": seo_report.soft_failures,
                "repairs": seo_report.repairs,
            },
            "session_id": session_id,
            "usage_report": usage_report,
            "generation_time": gen_time,
            "wp_published": False,
            "template_name": style_choice["template_name"],
            "layout_label": style_choice["layout_label"],
        }

        _progress("done")

        sess["draft"] = {"result": result, "session_id": session_id}
        session.persist()

        session.update_stage(key, REVIEWING)

        from slack_ui.blocks import build_chat_result_blocks
        blocks = build_chat_result_blocks(result, lang=lang)
        client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=f"Blog generated: {blog_data.get('title', '')}",
            blocks=blocks,
        )

        log.info("[%s][chat] generation finished: '%s' (took %s)", merchant_id, blog_data.get("title", ""), gen_time)

    except Exception as exc:
        log.exception("[%s][chat] pipeline failed: %s", merchant_id, exc)
        session.update_stage(key, session.GATHERING if not sess["draft"] else REVIEWING)
        say(text=f":x: {t('gen_failed', lang, error=str(exc))}",
            thread_ts=thread_ts)

    finally:
        try:
            save_to_disk()
        except Exception:
            pass


def _build_topic_from_params(params: dict) -> dict:
    return {
        "title": params.get("topic", "Blog Post"),
        "primary_keyword": params.get("primary_keyword", params.get("topic", "")),
        "secondary_keywords": params.get("secondary_keywords", []),
        "angle": params.get("angle", ""),
        "estimated_word_count": params.get("word_count", 1200),
    }


_VALID_USER_ACTIONS = ("raw", "enhance", "reference")


def _coerce_image_index(img_num) -> int | None:
    if isinstance(img_num, bool):
        return None
    if isinstance(img_num, int):
        return img_num - 1 if img_num >= 1 else None
    if isinstance(img_num, str) and img_num.strip().isdigit():
        n = int(img_num.strip())
        return n - 1 if n >= 1 else None
    return None


def _build_image_plan(
    params: dict,
    user_images: list[str],
    image_count: int,
    user_image_requests: dict[str, str] | None = None,
) -> dict[str, dict]:
    image_mode = params.get("image_mode", "")
    image_assignments = params.get("image_assignments", {})
    per_image_modes = params.get("per_image_modes", [])
    requests = user_image_requests or {}

    if not image_mode:
        image_mode = "user" if user_images else "generate"

    all_slots = [f"img_{i}" for i in range(1, image_count + 1)]
    plan: dict[str, dict] = {}

    def _user_entry(idx: int) -> dict:
        src = Path(user_images[idx])
        action = per_image_modes[idx] if idx < len(per_image_modes) else "raw"
        if action not in _VALID_USER_ACTIONS:
            log.warning("[image_plan] image %d has an invalid mode: %r, treated as raw", idx + 1, action)
            action = "raw"
        parts = src.name.split("_", 2)
        display_name = parts[2] if len(parts) >= 3 else src.name
        return {"source": "user", "action": action, "original_name": display_name, "path": str(src)}

    if image_mode == "generate" or (image_mode == "user" and not user_images):
        for slot in all_slots:
            plan[slot] = {"source": "ai", "action": "generate"}

    elif image_mode == "user":
        for i, slot in enumerate(all_slots):
            if i < len(user_images):
                plan[slot] = _user_entry(i)
            else:
                plan[slot] = {"source": "ai", "action": "generate"}

    elif image_mode == "mixed":
        for slot, img_num in image_assignments.items():
            idx = _coerce_image_index(img_num)
            if slot in all_slots and idx is not None:
                if 0 <= idx < len(user_images):
                    plan[slot] = _user_entry(idx)
                else:
                    log.warning("[image_plan] %s points to image %s, beyond the %d uploaded; switched to AI generation",
                                slot, img_num, len(user_images))
            elif slot in all_slots:
                log.warning("[image_plan] %s has an unreadable image number: %r; switched to AI generation", slot, img_num)
        for slot in all_slots:
            if slot not in plan:
                plan[slot] = {"source": "ai", "action": "generate"}

    else:
        for slot in all_slots:
            plan[slot] = {"source": "ai", "action": "generate"}

    for slot, desc in requests.items():
        if slot in plan and plan[slot]["action"] != "raw" and desc:
            plan[slot]["user_request"] = desc

    log.info("[image_plan] %s", {
        s: f"{p['action']}({p.get('original_name', '')}) req={p.get('user_request', '')[:30]}"
        for s, p in plan.items()
    })
    return plan


def _execute_image_plan(
    image_plan: dict[str, dict],
    blog_data: dict,
    merchant_id: str,
    session_id: str,
    output_dir: Path,
) -> dict[str, Path]:
    image_paths: dict[str, Path] = {}
    ai_generate_slots: list[str] = []

    img2img_slots: list[tuple[str, Path]] = []

    for slot, info in image_plan.items():
        action = info["action"]

        if action == "raw":
            src = Path(info["path"])
            if src.exists():
                image_paths[slot] = _process_single_user_image(src, "raw", slot, merchant_id, output_dir)
            else:
                log.warning("[%s][chat] user image not found: %s, slot %s switched to AI generation", merchant_id, src, slot)
                ai_generate_slots.append(slot)

        elif action in ("enhance", "reference"):
            src = Path(info["path"])
            if src.exists():
                img2img_slots.append((slot, src))
            else:
                log.warning("[%s][chat] user image not found: %s, slot %s switched to pure AI generation", merchant_id, src, slot)
                ai_generate_slots.append(slot)

        elif action == "generate":
            ai_generate_slots.append(slot)

        else:
            log.warning("[%s][chat] slot %s has an unknown action: %r, falling back to AI generation",
                        merchant_id, slot, action)
            ai_generate_slots.append(slot)

    if img2img_slots:
        generated = _generate_img2img(
            img2img_slots, image_plan, blog_data,
            merchant_id, session_id, output_dir,
        )
        image_paths.update(generated)

    if ai_generate_slots:
        generated = _generate_selected_images(blog_data, ai_generate_slots, merchant_id, session_id, output_dir)
        image_paths.update(generated)

    return image_paths


def _process_single_user_image(
    src: Path,
    mode: str,
    slot: str,
    merchant_id: str,
    output_dir: Path,
) -> Path:
    suffix = src.suffix or ".jpg"
    dest_name = f"{merchant_id}_chat_{slot}_{int(time.time())}{suffix}"
    dest = output_dir / dest_name

    shutil.copy2(src, dest)
    log.info("[%s][chat] image %s: copied original (%s) %s", merchant_id, slot, mode, src.name)

    return dest


def _generate_img2img(
    slots: list[tuple[str, Path]],
    image_plan: dict[str, dict],
    blog_data: dict,
    merchant_id: str,
    session_id: str,
    output_dir: Path,
) -> dict[str, Path]:
    image_paths: dict[str, Path] = {}
    raw_prompts = blog_data.get("image_prompts", {})
    seo_slug = blog_data.get("seo_slug", "blog")

    prompts_to_enhance = {slot: raw_prompts.get(slot, "") for slot, _ in slots if raw_prompts.get(slot)}
    if prompts_to_enhance:
        try:
            enhanced_prompts, _ = enhance_image_prompts(
                merchant_id, prompts_to_enhance,
                blog_data.get("title", ""), blog_data.get("excerpt", ""),
            )
        except Exception as e:
            log.warning("[%s][chat] Artist failed, using the raw prompt: %s", merchant_id, e)
            enhanced_prompts = prompts_to_enhance
    else:
        enhanced_prompts = {}

    try:
        seedream = SeedreamClient()
        for slot, src_path in slots:
            action = image_plan[slot]["action"]
            prompt = enhanced_prompts.get(slot, raw_prompts.get(slot, ""))

            if not prompt:
                keyword = blog_data.get("title", "professional business")
                if action == "enhance":
                    prompt = f"Enhance this photo: improve lighting, color grading, and overall quality. Related to {keyword}"
                else:
                    prompt = f"Create a new professional image inspired by this reference photo. Related to {keyword}"

            log.info("[%s][chat] image-to-image %s (%s): src=%s prompt=%s",
                     merchant_id, slot, action, src_path.name, prompt[:80])

            img_filename = f"{merchant_id}_chat_{seo_slug}_{int(time.time())}_{slot}.png"
            img_path = output_dir / img_filename

            urls = seedream.generate_image(prompt=prompt, images=[str(src_path)], size="2K")
            if urls:
                seedream.download_image(urls[0], img_path)
                image_paths[slot] = img_path
                record_usage(
                    merchant_id, "seedream", cfg.SEEDREAM_MODEL,
                    image_count=1, session_id=session_id,
                )

    except Exception as img_err:
        log.error("[%s][chat] image-to-image failed: %s", merchant_id, img_err)
        for slot, src_path in slots:
            if slot not in image_paths and src_path.exists():
                dest = _process_single_user_image(src_path, "raw", slot, merchant_id, output_dir)
                image_paths[slot] = dest
                log.warning("[%s][chat] %s image-to-image failed, falling back to the original", merchant_id, slot)

    return image_paths


def _generate_selected_images(
    blog_data: dict,
    slots: list[str],
    merchant_id: str,
    session_id: str,
    output_dir: Path,
) -> dict[str, Path]:
    image_paths: dict[str, Path] = {}
    raw_prompts = blog_data.get("image_prompts", {})

    prompts_to_enhance = {s: raw_prompts.get(s, "") for s in slots if raw_prompts.get(s)}

    if not prompts_to_enhance:
        keyword = blog_data.get("title", "professional business")
        prompts_to_enhance = {
            s: f"Professional high-quality image related to {keyword}"
            for s in slots
        }

    try:
        enhanced_prompts, _ = enhance_image_prompts(
            merchant_id, prompts_to_enhance,
            blog_data.get("title", ""), blog_data.get("excerpt", ""),
        )
    except Exception as e:
        log.warning("[%s][chat] Artist failed, using the raw prompt: %s", merchant_id, e)
        enhanced_prompts = prompts_to_enhance

    seo_slug = blog_data.get("seo_slug", "blog")
    try:
        seedream = SeedreamClient()
        for slot, prompt in enhanced_prompts.items():
            if not prompt:
                continue
            log.info("[%s][chat] generating the %s image...", merchant_id, slot)
            img_filename = f"{merchant_id}_chat_{seo_slug}_{int(time.time())}_{slot}.png"
            img_path = output_dir / img_filename
            urls = seedream.generate_image(prompt=prompt, size="2K")
            if urls:
                seedream.download_image(urls[0], img_path)
                image_paths[slot] = img_path
                record_usage(
                    merchant_id, "seedream", cfg.SEEDREAM_MODEL,
                    image_count=1, session_id=session_id,
                )
    except Exception as img_err:
        log.error("[%s][chat] image generation failed: %s", merchant_id, img_err)

    return image_paths


def _run_modification(
    sess: dict,
    params: dict,
    merchant_id: str,
    merchant_cfg: dict,
    session_id: str,
    output_dir: Path,
    say,
    client,
    thread_ts: str,
    channel: str,
):
    modify_scope = params["modify_scope"]
    modify_feedback = params["modify_feedback"]
    prev_result = sess["draft"].get("result", {})
    prev_blog_data = prev_result.get("blog_data", {})

    lang = sess.get("language", "en")
    say(text=t("working_on_mods", lang), thread_ts=thread_ts)

    blog_data = dict(prev_blog_data)

    need_text_change = modify_scope.get("title", False) or modify_scope.get("content", False)
    if need_text_change:
        feedback = {
            "score": prev_result.get("review_score", 70),
            "issues": [modify_feedback],
            "suggestions": [modify_feedback],
        }
        _img_count = len(blog_data.get("image_prompts", {})) or 3
        revised, _ = rewrite_blog(merchant_id, blog_data, feedback, round_num=1, mode="chat", image_count=_img_count)
        if modify_scope.get("title", False):
            blog_data["title"] = revised.get("title", blog_data["title"])
        if modify_scope.get("content", False):
            blog_data["content_html"] = revised.get("content_html", blog_data["content_html"])
            blog_data["excerpt"] = revised.get("excerpt", blog_data["excerpt"])
            blog_data["tags"] = revised.get("tags", blog_data["tags"])

    images_action = modify_scope.get("images", "keep")
    prev_image_paths = {}
    for slot, p in prev_result.get("image_paths", {}).items():
        prev_image_paths[slot] = Path(p)
    if not prev_image_paths and sess["draft"].get("session_id"):
        from store.blog_store import get_drafts
        drafts = get_drafts(merchant_id, limit=10)
        for d in drafts:
            if d.get("session_id") == sess["draft"]["session_id"]:
                for slot, p in d.get("image_paths", {}).items():
                    prev_image_paths[slot] = Path(p)
                break

    if images_action == "keep":
        image_paths = prev_image_paths
    elif images_action == "all":
        all_slots = (
            list(prev_image_paths.keys())
            or list(blog_data.get("image_prompts", {}).keys())
            or list(blog_data.get("image_alts", {}).keys())
            or [f"img_{i}" for i in range(1, 4)]
        )
        log.info("[%s][chat] regenerating every image, slots: %s", merchant_id, all_slots)
        image_paths = _generate_selected_images(blog_data, all_slots, merchant_id, session_id, output_dir)
    elif isinstance(images_action, list):
        image_paths = dict(prev_image_paths)
        for change in images_action:
            slot = change.get("slot", "")
            action = change.get("action", "")
            if action == "regenerate" and slot:
                new_imgs = _generate_selected_images(
                    blog_data, [slot], merchant_id, session_id, output_dir,
                )
                image_paths.update(new_imgs)
            elif action == "replace" and slot:
                idx = _coerce_image_index(change.get("image_num", 0))
                if idx is not None and 0 <= idx < len(sess["user_images"]):
                    src = Path(sess["user_images"][idx])
                    if src.exists():
                        dest = _process_single_user_image(src, "raw", slot, merchant_id, output_dir)
                        image_paths[slot] = dest
                else:
                    log.warning("[%s][chat] replace names an invalid image number: %r, slot %s skipped",
                                merchant_id, change.get("image_num"), slot)
    else:
        image_paths = prev_image_paths

    style_choice = pick_template_and_layout(merchant_id, merchant_cfg=merchant_cfg)
    timestamp = int(time.time())
    filename = f"{merchant_id}_chat_mod_{timestamp}_{uuid.uuid4().hex[:4]}.html"
    output_path = output_dir / filename

    preview_url = render_blog_html(
        blog_data=blog_data,
        image_paths=image_paths,
        merchant_cfg=merchant_cfg,
        output_path=output_path,
        template_file=style_choice["template_file"],
    )

    save_draft(
        merchant_id=merchant_id,
        title=blog_data.get("title", "Untitled"),
        filename=filename,
        preview_url=preview_url,
        blog_data=blog_data,
        review_score=prev_result.get("review_score", 0),
        session_id=session_id,
        image_paths={slot: str(p) for slot, p in image_paths.items()},
    )

    _mod_repairs = [r.note for r in repair_all(blog_data)]
    for _note in _mod_repairs:
        log.info("[%s][chat] deterministic repair after the edit: %s", merchant_id, _note)

    _mod_report = check_seo(
        blog_data, {},
        website=merchant_cfg.get("website") or merchant_cfg.get("wordpress_url") or "",
        expected_slots=tuple(image_paths.keys()) or None,
        brand_terms=(merchant_cfg.get("brand_voice") or {}).get("forbidden_terms") or [],
        catalog=load_catalog(merchant_id),
    )
    _mod_report.repairs = _mod_repairs
    log.info("[%s][chat] deterministic checks after the edit: %s", merchant_id, _mod_report.summary_line())
    for _f in _mod_report.hard_failures:
        log.warning("[%s][chat]   HARD FAIL: %s", merchant_id, _f)
    for _f in _mod_report.soft_failures:
        log.info("[%s][chat]   soft: %s", merchant_id, _f)

    result = {
        "success": True,
        "title": blog_data.get("title", "Untitled"),
        "preview_url": preview_url,
        "blog_data": blog_data,
        "image_paths": {slot: str(p) for slot, p in image_paths.items()},
        "review_score": prev_result.get("review_score", 0),
        "review_rounds": 0,
        "seo_checks": {
            "hard_ok": _mod_report.hard_ok,
            "passed": _mod_report.passed_checks,
            "hard_failures": _mod_report.hard_failures,
            "soft_failures": _mod_report.soft_failures,
            "repairs": _mod_report.repairs,
        },
        "session_id": session_id,
        "usage_report": format_usage_report(session_id),
        "generation_time": "modified",
        "wp_published": False,
        "template_name": style_choice["template_name"],
        "layout_label": style_choice["layout_label"],
    }

    sess["draft"] = {"result": result, "session_id": session_id}
    params.pop("modify_scope", None)
    params.pop("modify_feedback", None)
    session.persist()
    session.update_stage(sess["key"], REVIEWING)

    from slack_ui.blocks import build_chat_result_blocks
    blocks = build_chat_result_blocks(result, lang=lang)
    client.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=f"Modified: {blog_data.get('title', '')}",
        blocks=blocks,
    )
