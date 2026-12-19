"""Auto mode pipeline: scrape trends, pick a topic, research, write, review, generate images, render, optionally publish."""

import logging
import threading
import time
import uuid
from pathlib import Path

import config as cfg
from agents.researcher import analyze_and_pick_topics
from agents.copywriter import write_blog
from agents.artist import enhance_image_prompts
from core.merchant_config import get_seed_keywords
from pipeline.trend_scraper import scrape_trending
from pipeline.preview_server import render_blog_html
from pipeline.review_loop import run_review_loop
from channels.derive import derive_all
from retrieval.catalog import build_catalog_brief, load_catalog
from pipeline.web_researcher import research_topic
from services.template_selector import pick_template_and_layout
from services.seedream_client import SeedreamClient
from services.usage_tracker import record_usage, format_usage_report, save_to_disk, set_current_session
from services.wordpress_publisher import WordPressPublisher
from store.blog_store import save_draft, get_recent_titles

log = logging.getLogger(__name__)

_merchant_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _get_merchant_lock(merchant_id: str) -> threading.Lock:
    with _locks_lock:
        if merchant_id not in _merchant_locks:
            _merchant_locks[merchant_id] = threading.Lock()
        return _merchant_locks[merchant_id]


def _generate_single_inner(
    merchant_id: str,
    merchant_cfg: dict,
    session_id: str,
    topic_index: int = 0,
    pre_scraped_topics: list[dict] | None = None,
    exclude_template: str | None = None,
    exclude_layout: str | None = None,
    progress_cb=None,
    auto_publish: bool = True,
) -> dict:
    output_dir = Path(merchant_cfg.get("output_dir", str(cfg.OUTPUT_DIR / merchant_id)))
    output_dir.mkdir(parents=True, exist_ok=True)

    set_current_session(session_id)

    _t_start = time.time()

    def _progress(stage: str, extra: str = ""):
        if progress_cb:
            try:
                progress_cb(stage, extra)
            except Exception:
                log.warning("[%s] progress callback failed (stage=%s), ignored", merchant_id, stage)

    try:
        if pre_scraped_topics:
            topics = pre_scraped_topics
            log.info("[%s] using %d pre-scraped candidate topics", merchant_id, len(topics))
        else:
            _progress("scrape")
            log.info("[%s] Step 1: scraping trending keywords...", merchant_id)
            seed_keywords = get_seed_keywords(merchant_id)
            trending_data = scrape_trending(seed_keywords, max_total=cfg.SCRAPE_MAX_ITEMS)
            log.info("[%s] scraped %d keyword records", merchant_id, len(trending_data))

            _progress("research")
            recent_titles = get_recent_titles(merchant_id)
            topics, _ = analyze_and_pick_topics(
                merchant_id, trending_data, recent_titles, count=max(3, topic_index + 1)
            )

        if not topics or topic_index >= len(topics):
            return {
                "success": False, "error": "No suitable topics found",
                "session_id": session_id, "title": "", "preview_url": "",
            }

        chosen_topic = topics[topic_index]
        topic_title = chosen_topic.get("title", "")
        log.info("[%s] Step 1 done, topic: %s", merchant_id, topic_title)

        _progress("template", f"Topic: {topic_title}")
        style_choice = pick_template_and_layout(
            merchant_id,
            merchant_cfg=merchant_cfg,
            exclude_template=exclude_template,
            exclude_layout=exclude_layout,
        )
        log.info("[%s] style picked, template: %s | layout: %s",
                 merchant_id, style_choice["template_name"], style_choice["layout_label"])

        _progress("web", f"Template: {style_choice['template_name']} | Layout: {style_choice['layout_label']}")
        log.info("[%s] Step 1.8: researching competitor articles...", merchant_id)
        research_brief = research_topic(merchant_id, chosen_topic)
        if research_brief:
            log.info("[%s] Step 1.8 done, research brief %d chars", merchant_id, len(research_brief))
        else:
            log.info("[%s] Step 1.8 skipped: no research data, continuing", merchant_id)

        catalog = load_catalog(merchant_id)
        catalog_brief = build_catalog_brief(chosen_topic, catalog) if catalog else ""
        if catalog_brief:
            log.info("[%s] Step 1.9: catalog retrieval done, %d products injected into the prompt (of %d)",
                     merchant_id, catalog_brief.count("- **"), len(catalog.get("products", [])))
        else:
            log.info("[%s] Step 1.9: no catalog.json for this merchant, retrieval skipped (so is the grounding check)",
                     merchant_id)

        _progress("write", f"Topic: {topic_title}")
        log.info("[%s] Step 2: Copywriter writing...", merchant_id)
        blog_data, _ = write_blog(
            merchant_id, chosen_topic,
            layout_prompt=style_choice["layout_prompt"],
            research_brief=research_brief,
            catalog_brief=catalog_brief,
        )
        log.info("[%s] Step 2 done: '%s'", merchant_id, blog_data.get("title", ""))

        review_score, review_rounds, seo_report = run_review_loop(
            merchant_id, blog_data, chosen_topic,
            merchant_cfg=merchant_cfg,
            mode="auto", image_count=3,
            progress_cb=_progress,
        )

        channel_atoms = derive_all(merchant_id, blog_data, chosen_topic,
                                   merchant_cfg=merchant_cfg)
        if channel_atoms:
            _ok = sum(1 for a in channel_atoms if not a.blocked)
            log.info("[%s] Step 3.5 done: %d/%d channel atoms usable (cost $%.4f)",
                     merchant_id, _ok, len(channel_atoms),
                     sum(a.cost for a in channel_atoms))

        _progress("artist", f"Score: {review_score}/100")
        log.info("[%s] Step 4: Artist enhancing image prompts...", merchant_id)
        raw_image_prompts = blog_data.get("image_prompts", {})
        if isinstance(raw_image_prompts, dict) and raw_image_prompts:
            enhanced_prompts, _ = enhance_image_prompts(
                merchant_id, raw_image_prompts,
                blog_data.get("title", ""), blog_data.get("excerpt", ""),
            )
        else:
            enhanced_prompts = {
                "hero": f"Professional high-quality image related to {chosen_topic.get('primary_keyword', '')}",
                "mid": f"Detail shot illustrating {chosen_topic.get('primary_keyword', '')}",
                "end": "Professional business environment, trust and reliability",
            }
        log.info("[%s] Step 4 done", merchant_id)

        _progress("image", "Generating 3 images (hero, mid, end)")
        log.info("[%s] Step 5: generating images...", merchant_id)
        image_paths = {}
        seo_slug = blog_data.get("seo_slug", "blog")
        try:
            seedream = SeedreamClient()
            for slot, prompt in enhanced_prompts.items():
                if not prompt:
                    continue
                log.info("[%s] generating the %s image...", merchant_id, slot)
                img_filename = f"{merchant_id}_{seo_slug}_{int(time.time())}_{slot}.png"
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
            log.error("[%s] image generation failed: %s", merchant_id, img_err)

        log.info("[%s] Step 5 done: %d images generated", merchant_id, len(image_paths))

        _progress("render", f"{len(image_paths)} images ready")
        log.info("[%s] Step 6: assembling and saving HTML...", merchant_id)
        timestamp = int(time.time())
        filename = f"{merchant_id}_{timestamp}_{uuid.uuid4().hex[:4]}.html"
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
        log.info("[%s] Step 6 done, preview: %s", merchant_id, preview_url)

        wp_result = {}
        wp_url = merchant_cfg.get("wordpress_url", "")
        if wp_url and auto_publish:
            _progress("publish", "Uploading images & publishing to WordPress")
            log.info("[%s] Step 7: publishing to WordPress...", merchant_id)
            try:
                publisher = WordPressPublisher(merchant_id, merchant_cfg)
                wp_result = publisher.publish_blog(
                    blog_data=blog_data,
                    image_paths=image_paths,
                    status="private",
                )
                if wp_result.get("success"):
                    log.info("[%s] Step 7 done: WP ID=%d URL=%s",
                             merchant_id, wp_result.get("post_id", 0), wp_result.get("post_url", ""))
                else:
                    log.warning("[%s] Step 7 WordPress publish failed: %s",
                                merchant_id, wp_result.get("error", "Unknown"))
            except Exception as wp_err:
                log.error("[%s] Step 7 WordPress publish raised: %s", merchant_id, wp_err)
                wp_result = {"success": False, "error": str(wp_err)}
        elif not wp_url:
            log.info("[%s] WordPress publish skipped (no wordpress_url configured)", merchant_id)
        else:
            log.info("[%s] WordPress publish skipped (manual mode, waiting for the user)", merchant_id)

        usage_report = format_usage_report(session_id)
        total_seconds = int(time.time() - _t_start)
        total_minutes = total_seconds // 60
        total_secs = total_seconds % 60
        generation_time = f"{total_minutes}m {total_secs}s" if total_minutes else f"{total_secs}s"
        log.info("[%s] pipeline finished (took %s)", merchant_id, generation_time)

        return {
            "success": True,
            "title": blog_data.get("title", "Untitled"),
            "preview_url": preview_url,
            "blog_data": blog_data,
            "review_score": review_score,
            "review_rounds": review_rounds,
            "channel_atoms": [
                {
                    "channel": a.channel, "label": a.label, "content": a.content,
                    "blocked": a.blocked, "attempts": a.attempts, "cost": a.cost,
                    "hard_failures": (a.report.hard_failures if a.report else []),
                    "soft_failures": (a.report.soft_failures if a.report else []),
                }
                for a in channel_atoms
            ],
            "seo_checks": {
                "hard_ok": seo_report.hard_ok,
                "passed": seo_report.passed_checks,
                "hard_failures": seo_report.hard_failures,
                "soft_failures": seo_report.soft_failures,
                "repairs": seo_report.repairs,
            },
            "session_id": session_id,
            "usage_report": usage_report,
            "generation_time": generation_time,
            "wp_published": wp_result.get("success", False),
            "wp_post_url": wp_result.get("post_url", ""),
            "wp_edit_url": wp_result.get("edit_url", ""),
            "wp_post_id": wp_result.get("post_id", 0),
            "template_file": style_choice["template_file"],
            "template_name": style_choice["template_name"],
            "layout_name": style_choice["layout_name"],
            "layout_label": style_choice["layout_label"],
        }

    except Exception as exc:
        log.exception("[%s] blog generation failed: %s", merchant_id, exc)
        return {
            "success": False,
            "error": str(exc),
            "session_id": session_id,
            "title": "",
            "preview_url": "",
            "usage_report": format_usage_report(session_id),
        }


def generate_single_blog(
    merchant_id: str,
    merchant_cfg: dict,
    session_id: str = "",
    topic_index: int = 0,
    pre_scraped_topics: list[dict] | None = None,
    progress_cb=None,
    auto_publish: bool = True,
) -> dict:
    """Generate one article for a merchant. One generation per merchant at a time."""
    if not session_id:
        session_id = f"{merchant_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}"

    merchant_lock = _get_merchant_lock(merchant_id)
    if not merchant_lock.acquire(timeout=5):
        log.warning("[%s] generation lock is held: another generation is running", merchant_id)
        return {
            "success": False,
            "error": "Another generation is already running for this merchant. Please wait.",
            "session_id": session_id, "title": "", "preview_url": "",
        }

    try:
        return _generate_single_inner(
            merchant_id, merchant_cfg, session_id, topic_index, pre_scraped_topics,
            exclude_template=None, exclude_layout=None,
            progress_cb=progress_cb,
            auto_publish=auto_publish,
        )
    finally:
        merchant_lock.release()
        try:
            save_to_disk()
        except Exception:
            log.warning("[%s] could not persist usage data", merchant_id)


def generate_multiple_blogs(
    merchant_id: str,
    merchant_cfg: dict,
    count: int = 1,
    progress_cb=None,
    auto_publish: bool = True,
) -> list[dict]:
    """Generate several articles for a merchant from one trend scrape."""
    log.info("[%s] starting a batch of %d blogs", merchant_id, count)

    merchant_lock = _get_merchant_lock(merchant_id)
    if not merchant_lock.acquire(timeout=5):
        log.warning("[%s] generation lock is held, batch skipped", merchant_id)
        return [{"success": False, "error": "Another generation is already running.", "title": "", "preview_url": ""}]

    try:
        seed_keywords = get_seed_keywords(merchant_id)
        trending_data = scrape_trending(seed_keywords, max_total=cfg.SCRAPE_MAX_ITEMS)
        log.info("[%s] scraped %d keyword records", merchant_id, len(trending_data))

        recent_titles = get_recent_titles(merchant_id)
        topics, _ = analyze_and_pick_topics(
            merchant_id, trending_data, recent_titles, count=count,
        )

        if not topics:
            log.error("[%s] no topic could be picked", merchant_id)
            return [{"success": False, "error": "No topics found", "title": "", "preview_url": ""}]

        results = []
        prev_template = None
        prev_layout = None
        for i in range(min(count, len(topics))):
            log.info("[%s] generating blog %d/%d...", merchant_id, i + 1, count)
            session_id = f"{merchant_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}"

            def _batch_progress(stage, extra="", _idx=i):
                if progress_cb:
                    progress_cb(stage, extra, post_index=_idx + 1, post_total=count)

            result = _generate_single_inner(
                merchant_id=merchant_id,
                merchant_cfg=merchant_cfg,
                session_id=session_id,
                topic_index=i,
                pre_scraped_topics=topics,
                exclude_template=prev_template,
                exclude_layout=prev_layout,
                progress_cb=_batch_progress,
                auto_publish=auto_publish,
            )
            results.append(result)

            if result.get("success"):
                prev_template = result.get("template_file")
                prev_layout = result.get("layout_name")

        log.info("[%s] batch finished: %d/%d succeeded",
                 merchant_id, sum(1 for r in results if r.get("success")), count)

        return results
    finally:
        merchant_lock.release()
        try:
            save_to_disk()
        except Exception:
            log.warning("[%s] could not persist usage data", merchant_id)
