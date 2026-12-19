"""Slack bot entry point (Bolt, Socket Mode): loads merchants, starts the preview server and the scheduler, routes messages and button clicks."""

import logging
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

import config as cfg
import scheduler
from core.merchant_config import load_all_merchants, get_merchant_by_channel
from core.channel_router import parse_auto_command
from core import session as chat_session
from core.session import GATHERING, CONFIRMING, GENERATING, REVIEWING, DONE
from core.i18n import t, resolve_language
from agents.conversation import chat_and_maybe_generate
from pipeline.blog_generator import generate_multiple_blogs
from pipeline.preview_server import start_preview_server
from services.image_downloader import download_slack_file
from slack_ui.blocks import (
    build_batch_summary_blocks,
    build_schedule_status_blocks,
    build_generating_message,
    build_progress_blocks,
)
from services.wordpress_publisher import WordPressPublisher
from store.blog_store import (
    get_drafts,
    mark_published,
    release_publish_claim,
    try_claim_publish,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(cfg.LOGS_DIR / "bot.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)

app = App(token=cfg.SLACK_BOT_TOKEN)

_bot_user_id: str = ""

_EVENT_TTL_SECONDS = 300
_MAX_PROCESSED_EVENTS = 500
_processed_events: "OrderedDict[str, float]" = OrderedDict()
_processed_lock = threading.Lock()


def _claim_event(event_ts: str) -> bool:
    if not event_ts:
        return True

    now = time.time()
    with _processed_lock:
        seen_at = _processed_events.get(event_ts)
        if seen_at is not None and now - seen_at < _EVENT_TTL_SECONDS:
            return False

        _processed_events[event_ts] = now
        _processed_events.move_to_end(event_ts)

        if len(_processed_events) > _MAX_PROCESSED_EVENTS:
            for ts in [k for k, v in _processed_events.items() if now - v >= _EVENT_TTL_SECONDS]:
                del _processed_events[ts]
            while len(_processed_events) > _MAX_PROCESSED_EVENTS:
                _processed_events.popitem(last=False)

        return True


@app.event("message")
def handle_message(event: dict, say, client) -> None:
    """Route a channel message to the auto command flow or the chat flow."""
    if not _claim_event(event.get("ts", "")):
        return

    user = event.get("user", "")
    subtype = event.get("subtype")
    log.info("message event: user=%s subtype=%s thread_ts=%s ts=%s files=%s text=%s",
             user, subtype, event.get("thread_ts"), event.get("ts"),
             [f.get("name") for f in event.get("files", [])],
             (event.get("text") or "")[:80])

    if user == _bot_user_id:
        return

    if event.get("bot_id"):
        return

    if subtype and subtype not in ("file_share",):
        return

    text = event.get("text", "").strip()
    channel = event.get("channel", "")
    thread_ts = event.get("thread_ts")
    message_ts = event.get("ts", "")

    if thread_ts:
        existing_session = chat_session.get(chat_session.make_key(channel, thread_ts))
        if existing_session:
            _handle_chat_message(event, existing_session, text, say, client)
            return

    if f"<@{_bot_user_id}>" not in text:
        return

    text = text.replace(f"<@{_bot_user_id}>", "").strip()

    if text.lower().startswith("publish"):
        _handle_publish(text, channel, say, client)
        return

    cmd = parse_auto_command(text)
    if cmd is not None:
        _handle_auto_command(cmd, channel, user, say, client)
        return

    _start_chat_session(event, text, message_ts, channel, say, client)


def _start_chat_session(event: dict, text: str, message_ts: str, channel: str, say, client):
    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        say(":warning: This channel is not linked to any merchant. Please check merchant configuration.")
        return

    merchant_id = merchant_cfg["merchant_id"]

    sess = chat_session.get_or_create(message_ts, channel)
    log.info("[%s] new chat session: thread=%s user=%s", merchant_id, message_ts, event.get("user", ""))

    if text:
        sess["language"] = resolve_language(sess.get("language", "en"), text)
        chat_session.persist()

    new_images = _download_event_images(event, sess, client)
    if new_images:
        lang = sess.get("language", "en")
        total = len(sess.get("user_images", []))
        img_lines = "\n".join(f":frame_with_picture: Image {total - len(new_images) + i + 1}: `{name}`"
                              for i, name in enumerate(new_images))
        say(text=f":white_check_mark: *{t('received_images', lang, count=len(new_images))}* ({t('total_images', lang, total=total)})\n{img_lines}",
            thread_ts=message_ts)

    if text:
        chat_session.add_message(sess["key"], "user", text)

    def _thread_say(**kwargs):
        kwargs.setdefault("thread_ts", message_ts)
        return say(**kwargs)

    threading.Thread(
        target=_safe_run,
        args=(chat_and_maybe_generate, sess, text, _thread_say, client, merchant_id, merchant_cfg),
        daemon=True,
        name=f"chat-{merchant_id}-{message_ts[:10]}",
    ).start()


def _handle_chat_message(event: dict, sess: dict, text: str, say, client):
    thread_ts = sess["thread_ts"]
    channel = sess["channel"]
    key = sess["key"]

    text = re.sub(r"<@[A-Z0-9]+>\s*", "", text).strip()

    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        return
    merchant_id = merchant_cfg["merchant_id"]

    if text:
        sess["language"] = resolve_language(sess.get("language", "en"), text)
        chat_session.persist()
    lang = sess.get("language", "en")

    new_images = _download_event_images(event, sess, client)
    if new_images:
        total = len(sess.get("user_images", []))
        img_lines = "\n".join(f":frame_with_picture: Image {total - len(new_images) + i + 1}: `{name}`"
                              for i, name in enumerate(new_images))
        say(text=f":white_check_mark: *{t('received_images', lang, count=len(new_images))}* ({t('total_images', lang, total=total)})\n{img_lines}",
            thread_ts=thread_ts)

    def _thread_say(**kwargs):
        kwargs.setdefault("thread_ts", thread_ts)
        return say(**kwargs)

    stage = sess["stage"]

    if stage == GATHERING:
        if text:
            chat_session.add_message(key, "user", text)
        threading.Thread(
            target=_safe_run,
            args=(chat_and_maybe_generate, sess, text, _thread_say, client, merchant_id, merchant_cfg),
            daemon=True,
        ).start()

    elif stage == CONFIRMING:
        if text:
            chat_session.update_stage(key, GATHERING)
            chat_session.add_message(key, "user", text)
            threading.Thread(
                target=_safe_run,
                args=(chat_and_maybe_generate, sess, text, _thread_say, client, merchant_id, merchant_cfg),
                daemon=True,
            ).start()
        else:
            _thread_say(text=t("confirm_or_adjust", lang))

    elif stage == GENERATING:
        _thread_say(text=f"{t('still_generating', lang)} :hourglass_flowing_sand:")

    elif stage == REVIEWING:
        if text:
            chat_session.update_stage(key, GATHERING)
            chat_session.add_message(key, "user", text)
            threading.Thread(
                target=_safe_run,
                args=(chat_and_maybe_generate, sess, text, _thread_say, client, merchant_id, merchant_cfg),
                daemon=True,
            ).start()
        else:
            _thread_say(text=t("click_or_change", lang))

    elif stage == DONE:
        chat_session.update_stage(key, GATHERING)
        if text:
            chat_session.add_message(key, "user", text)
        threading.Thread(
            target=_safe_run,
            args=(chat_and_maybe_generate, sess, text, _thread_say, client, merchant_id, merchant_cfg),
            daemon=True,
        ).start()


def _download_event_images(event: dict, sess: dict, client) -> list[str]:
    token = cfg.SLACK_BOT_TOKEN
    files = event.get("files", [])

    if not files:
        files = _fetch_files_from_api(client, event.get("channel", ""), event.get("ts", ""))

    downloaded_file_ids = set()
    if sess:
        downloaded_file_ids = set(sess.get("_downloaded_file_ids") or set())

    new_names: list[str] = []
    for f in files:
        file_id = f.get("id", "")
        if f.get("mimetype", "").startswith("image/") and file_id not in downloaded_file_ids:
            path = download_slack_file(f["url_private"], f["name"], token)
            if path:
                chat_session.add_user_image(sess["key"], path)
                downloaded_file_ids.add(file_id)
                new_names.append(f["name"])
                log.info("user image downloaded: %s -> %s", f["name"], path)

    if sess:
        sess["_downloaded_file_ids"] = downloaded_file_ids
        if new_names:
            chat_session.persist()

    return new_names


def _fetch_files_from_api(client, channel: str, ts: str) -> list:
    if not ts:
        return []
    try:
        resp = client.conversations_replies(
            channel=channel, ts=ts, limit=1, inclusive=True,
        )
        for msg in resp.get("messages", []):
            if msg.get("ts") == ts and msg.get("files"):
                log.info("fetched %d files through the API", len(msg["files"]))
                return msg["files"]
    except Exception as e:
        log.warning("could not fetch message attachments: %s", e)
    return []


@app.action("chat_confirm_generate")
def handle_chat_confirm_generate(ack, body, say, client) -> None:
    """The user confirmed the parameters: start generating."""
    ack()
    thread_ts = _get_thread_ts_from_body(body)
    channel = body.get("channel", {}).get("id", "")
    if not thread_ts:
        return

    key = chat_session.make_key(channel, thread_ts)
    sess = chat_session.get(key)
    if not sess:
        client.chat_postMessage(
            channel=channel, thread_ts=thread_ts,
            text=t("session_expired", "en"),
        )
        return

    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        return
    merchant_id = merchant_cfg["merchant_id"]

    lang = sess.get("language", "en")

    if not chat_session.try_begin_generating(key):
        client.chat_postMessage(
            channel=channel, thread_ts=thread_ts,
            text=f"{t('still_generating', lang)} :hourglass_flowing_sand:",
        )
        return

    client.chat_postMessage(
        channel=channel, thread_ts=thread_ts,
        text=f":rocket: {t('starting_generation', lang)}",
    )

    def _thread_say(**kwargs):
        kwargs.setdefault("thread_ts", thread_ts)
        return say(**kwargs)

    from pipeline.chat_generator import run_chat_pipeline
    threading.Thread(
        target=_safe_run,
        args=(run_chat_pipeline, sess, merchant_id, merchant_cfg, _thread_say, client),
        daemon=True,
    ).start()


@app.action("chat_confirm_edit")
def handle_chat_confirm_edit(ack, body, client) -> None:
    """The user wants to adjust the parameters: back to GATHERING."""
    ack()
    thread_ts = _get_thread_ts_from_body(body)
    channel = body.get("channel", {}).get("id", "")
    if not thread_ts:
        return

    key = chat_session.make_key(channel, thread_ts)
    sess = chat_session.get(key)
    if not sess:
        return

    lang = sess.get("language", "en")
    chat_session.update_stage(key, GATHERING)
    client.chat_postMessage(
        channel=channel, thread_ts=thread_ts,
        text=f":pencil2: {t('no_problem_adjust', lang)}",
    )


@app.action(re.compile(r"^chat_regenerate_"))
def handle_chat_regenerate(ack, body, say, client) -> None:
    """Handle the Regenerate button in chat mode."""
    ack()
    thread_ts = _get_thread_ts_from_body(body)
    channel = body.get("channel", {}).get("id", "")
    if not thread_ts:
        return

    key = chat_session.make_key(channel, thread_ts)
    sess = chat_session.get(key)
    if not sess:
        client.chat_postMessage(
            channel=channel, thread_ts=thread_ts,
            text=t("session_expired", "en"),
        )
        return

    lang = sess.get("language", "en")
    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        return
    merchant_id = merchant_cfg["merchant_id"]

    if not chat_session.try_begin_generating(key):
        client.chat_postMessage(
            channel=channel, thread_ts=thread_ts,
            text=f"{t('still_generating', lang)} :hourglass_flowing_sand:",
        )
        return

    client.chat_postMessage(
        channel=channel, thread_ts=thread_ts,
        text=f":arrows_counterclockwise: {t('regenerating', lang)}",
    )

    def _thread_say(**kwargs):
        kwargs.setdefault("thread_ts", thread_ts)
        return say(**kwargs)

    from pipeline.chat_generator import run_chat_pipeline
    threading.Thread(
        target=_safe_run,
        args=(run_chat_pipeline, sess, merchant_id, merchant_cfg, _thread_say, client),
        daemon=True,
    ).start()


def _get_thread_ts_from_body(body: dict) -> str | None:
    message = body.get("message", {})
    return message.get("thread_ts") or message.get("ts")


def _handle_auto_command(cmd, channel: str, user: str, say, client):
    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        say(":warning: This channel is not linked to any merchant. Please check merchant configuration.")
        return

    merchant_id = merchant_cfg["merchant_id"]
    store_name = merchant_cfg.get("store_name", merchant_id)

    log.info("[%s] command received: %s (channel=%s, user=%s)", merchant_id, cmd.action, channel, user)

    if cmd.action == "generate":
        count = cmd.count

        init_resp = client.chat_postMessage(
            channel=channel,
            text=f"Generating {count} blog post(s) for {store_name}...",
            blocks=build_generating_message(store_name, count),
        )
        progress_ts = init_resp["ts"]

        def _do_generate():
            try:
                def _on_progress(stage, extra="", post_index=1, post_total=count):
                    try:
                        blocks = build_progress_blocks(
                            store_name, stage,
                            post_index=post_index, post_total=post_total,
                            extra_info=extra,
                            auto_publish=False,
                        )
                        client.chat_update(
                            channel=channel, ts=progress_ts,
                            text=f"Generating blog for {store_name}...",
                            blocks=blocks,
                        )
                    except Exception:
                        pass

                results = generate_multiple_blogs(
                    merchant_id, merchant_cfg, count,
                    progress_cb=_on_progress,
                    auto_publish=False,
                )

                try:
                    done_blocks = build_progress_blocks(
                        store_name, "done",
                        post_index=count, post_total=count,
                    )
                    client.chat_update(
                        channel=channel, ts=progress_ts,
                        text=f"Blog generation complete for {store_name}",
                        blocks=done_blocks,
                    )
                except Exception:
                    pass

                blocks = build_batch_summary_blocks(results, store_name)
                client.chat_postMessage(
                    channel=channel,
                    text=f"Generated {len(results)} blog posts for {store_name}",
                    blocks=blocks,
                )
            except Exception as exc:
                log.exception("[%s] generation failed: %s", merchant_id, exc)
                client.chat_postMessage(
                    channel=channel,
                    text=f":x: Blog generation failed: {exc}",
                )

        thread = threading.Thread(target=_do_generate, daemon=True,
                                  name=f"gen-{merchant_id}")
        thread.start()

    elif cmd.action == "schedule_on":
        times = scheduler.schedule_on(merchant_id, channel, cmd.times or None)
        times_str = ", ".join(times)
        say(f":white_check_mark: *Schedule activated for {store_name}*\n"
            f"Posts will be generated daily at: *{times_str}*\n"
            f"Each time slot will trigger a fresh keyword scrape + blog generation.")

    elif cmd.action == "schedule_off":
        scheduler.schedule_off(merchant_id)
        say(f":no_entry_sign: *Schedule deactivated for {store_name}*\n"
            f"No more automatic blog generation. Use `auto` to generate manually.")

    elif cmd.action == "status":
        status = scheduler.get_schedule_status(merchant_id)
        recent_drafts = get_drafts(merchant_id, limit=5)
        blocks = build_schedule_status_blocks(
            store_name,
            status.get("active", False),
            status.get("times", []),
            recent_drafts,
        )
        say(text=f"Schedule status for {store_name}", blocks=blocks)


def _handle_publish(text: str, channel: str, say, client) -> None:
    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        say(":warning: This channel is not linked to any merchant.")
        return

    merchant_id = merchant_cfg["merchant_id"]
    store_name = merchant_cfg.get("store_name", merchant_id)
    wp_url = merchant_cfg.get("wordpress_url", "")

    if not wp_url:
        say(f":warning: *{store_name}* has no WordPress URL configured in merchant.json.")
        return

    drafts = get_drafts(merchant_id, limit=1)
    if not drafts:
        say(f":warning: No drafts found for *{store_name}*. Generate a blog first with `@bot auto 1`.")
        return

    session_id = drafts[0].get("session_id", "")
    claimed, draft = try_claim_publish(merchant_id, session_id)
    if not claimed:
        status = draft.get("status", "")
        if status == "published":
            say(f":information_source: *{draft.get('title', '')}* is already published: <{draft.get('wp_post_url', '')}|View on WordPress>")
        elif status == "publishing":
            say(":hourglass_flowing_sand: This draft is already being published, please wait...")
        else:
            say(f":warning: Draft not found (session: `{session_id}`)")
        return

    draft_title = draft.get("title", "Untitled")

    say(f":outbox_tray: Publishing *{draft_title}* to WordPress (private)...")

    try:
        publisher = WordPressPublisher(merchant_id, merchant_cfg)

        blog_data = {
            "title": draft_title,
            "content_html": draft.get("content_html", ""),
            "excerpt": draft.get("excerpt", ""),
            "tags": draft.get("tags", []),
            "seo_slug": draft.get("seo_slug", ""),
            "image_alts": draft.get("image_alts", {}),
        }

        image_paths = {}
        saved_paths = draft.get("image_paths", {})
        for slot, path_str in saved_paths.items():
            p = Path(path_str)
            if p.exists():
                image_paths[slot] = p

        wp_result = publisher.publish_blog(
            blog_data=blog_data,
            image_paths=image_paths,
            status="private",
        )

        if wp_result.get("success"):
            mark_published(merchant_id, session_id, wp_result)
            post_url = wp_result.get("post_url", "")
            edit_url = wp_result.get("edit_url", "")
            img_count = wp_result.get("images_uploaded", 0)
            tag_count = wp_result.get("tags_count", 0)
            image_names = wp_result.get("image_names", {})
            img_lines = "\n".join(
                f"  • `{slot}`: `{name}`" for slot, name in image_names.items()
            ) if image_names else "  (none)"
            say(
                f":white_check_mark: *Published to WordPress!*\n\n"
                f":page_facing_up: *Title:* {draft_title}\n"
                f":framed_picture: *Images:* {img_count}/3 uploaded\n{img_lines}\n"
                f":label: *Tags:* {tag_count}\n"
                f":lock: *Status:* Private\n"
                f":link: *Post:* <{post_url}|View on WordPress>\n"
                f":pencil2: *Edit:* <{edit_url}|Open in WP Admin>"
            )
        else:
            release_publish_claim(merchant_id, session_id)
            error = wp_result.get("error", "Unknown error")
            say(f":x: *WordPress publish failed:* {error}")

    except Exception as exc:
        release_publish_claim(merchant_id, session_id)
        log.exception("[%s] Manual publish failed: %s", merchant_id, exc)
        say(f":x: *Publish error:* {exc}")


@app.action(re.compile(r"^wp_publish_"))
def handle_publish_button(ack, body, client) -> None:
    """Handle the Publish button."""
    ack()

    action_id = body["actions"][0]["action_id"]
    session_id = action_id.replace("wp_publish_", "")
    channel = body["channel"]["id"]
    user = body["user"]["id"]

    merchant_cfg = get_merchant_by_channel(channel)
    if not merchant_cfg:
        client.chat_postMessage(channel=channel, text=":warning: This channel is not linked to any merchant.")
        return

    merchant_id = merchant_cfg["merchant_id"]
    store_name = merchant_cfg.get("store_name", merchant_id)

    thread_ts = body.get("message", {}).get("thread_ts")
    claimed, draft = try_claim_publish(merchant_id, session_id)
    if not claimed:
        status = draft.get("status", "")
        if status == "published":
            msg = (f":information_source: *{draft.get('title', '')}* is already published: "
                   f"<{draft.get('wp_post_url', '')}|View on WordPress>")
        elif status == "publishing":
            msg = ":hourglass_flowing_sand: Already publishing this draft, please wait..."
        else:
            msg = f":warning: Draft not found (session: `{session_id}`)"
        client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=msg)
        return

    draft_title = draft.get("title", "Untitled")

    if thread_ts:
        sess_key = chat_session.make_key(channel, thread_ts)
        if chat_session.get(sess_key):
            chat_session.update_stage(sess_key, DONE)

    progress_resp = client.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=f":hourglass_flowing_sand: Publishing *{draft_title}* to WordPress...",
    )
    progress_ts = progress_resp["ts"]

    log.info("[%s] Publish button clicked: session=%s title=%s user=%s",
             merchant_id, session_id, draft_title, user)

    try:
        publisher = WordPressPublisher(merchant_id, merchant_cfg)

        blog_data = {
            "title": draft_title,
            "content_html": draft.get("content_html", ""),
            "excerpt": draft.get("excerpt", ""),
            "tags": draft.get("tags", []),
            "seo_slug": draft.get("seo_slug", ""),
            "image_alts": draft.get("image_alts", {}),
        }

        image_paths = {}
        saved_paths = draft.get("image_paths", {})
        for slot, path_str in saved_paths.items():
            p = Path(path_str)
            if p.exists():
                image_paths[slot] = p
            else:
                log.warning("[%s] image file not found: %s", merchant_id, path_str)

        wp_result = publisher.publish_blog(
            blog_data=blog_data,
            image_paths=image_paths,
            status="private",
        )

        if wp_result.get("success"):
            mark_published(merchant_id, session_id, wp_result)
            post_url = wp_result.get("post_url", "")
            edit_url = wp_result.get("edit_url", "")
            img_count = wp_result.get("images_uploaded", 0)
            tag_count = wp_result.get("tags_count", 0)
            image_names = wp_result.get("image_names", {})
            img_lines = "\n".join(
                f"  • `{slot}`: `{name}`" for slot, name in image_names.items()
            ) if image_names else "  (none)"
            publish_text = (
                f":white_check_mark: *Published to WordPress!*\n"
                f":page_facing_up: *Title:* {draft_title}\n"
                f":framed_picture: *Images:* {img_count}/3 uploaded\n{img_lines}\n"
                f":label: *Tags:* {tag_count}\n"
                f":lock: *Status:* Private\n"
                f":link: *Post:* <{post_url}|View on WordPress>\n"
                f":pencil2: *Edit:* <{edit_url}|Open in WP Admin>"
            )
            client.chat_update(
                channel=channel, ts=progress_ts,
                text=f"Published: {draft_title}",
                blocks=[{
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": publish_text},
                }],
            )
        else:
            release_publish_claim(merchant_id, session_id)
            error = wp_result.get("error", "Unknown error")
            client.chat_update(
                channel=channel, ts=progress_ts,
                text=f":x: *Publish failed:* {draft_title}: {error}",
            )

    except Exception as exc:
        release_publish_claim(merchant_id, session_id)
        log.exception("[%s] Button publish failed: %s", merchant_id, exc)
        client.chat_postMessage(channel=channel, text=f":x: *Publish error:* {exc}")


@app.event("app_mention")
def handle_mention(event: dict, say, client) -> None:
    """Handle app_mention events that the message handler did not cover."""
    log.info("app_mention event: user=%s thread_ts=%s ts=%s",
             event.get("user"), event.get("thread_ts"), event.get("ts", ""))
    handle_message(event, say, client)


def _safe_run(func, *args):
    try:
        func(*args)
    except Exception:
        log.exception("background thread failed: %s", func.__name__)


def main() -> None:
    """Start everything and block on the Slack socket."""
    global _bot_user_id

    log.info("=" * 60)
    log.info("Digital Blog Worker — Starting up")
    log.info("=" * 60)

    if not cfg.SLACK_BOT_TOKEN or not cfg.SLACK_APP_TOKEN:
        log.error("SLACK_BOT_TOKEN or SLACK_APP_TOKEN is missing")
        sys.exit(1)

    if not cfg.OPENAI_API_KEY:
        log.error("OPENAI_API_KEY is missing")
        sys.exit(1)

    log.info("Step 1: loading merchant configs...")
    load_all_merchants()

    log.info("Step 2: resolving the bot identity...")
    auth_resp = app.client.auth_test()
    _bot_user_id = auth_resp.get("user_id", "")
    log.info("Bot user_id: %s", _bot_user_id)

    log.info("Step 3: restoring chat sessions...")
    chat_session.load_from_disk()

    log.info("Step 4: starting the preview server...")
    start_preview_server()

    log.info("Step 5: starting the scheduler...")
    scheduler.init(app.client)

    log.info("Step 6: starting Slack Socket Mode...")
    log.info("=" * 60)
    log.info("Bot is ready! Listening for commands and chat in merchant channels.")
    log.info("=" * 60)

    handler = SocketModeHandler(app, cfg.SLACK_APP_TOKEN)
    handler.start()


if __name__ == "__main__":
    main()
