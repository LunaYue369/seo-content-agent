"""Renders an article into a standalone HTML file and serves the output folder for previews."""

import base64
import logging
import math
import os
import re
import threading
from datetime import date
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import quote

import config as cfg

log = logging.getLogger(__name__)

_server_started = False
_server_lock = threading.Lock()


def _image_to_data_uri(image_path: Path) -> str:
    if not image_path or not image_path.exists():
        return ""
    suffix = image_path.suffix.lower()
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp"}.get(suffix, "image/png")
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")
    return f"data:{mime};base64,{b64}"


def render_blog_html(
    blog_data: dict,
    image_paths: dict[str, Path],
    merchant_cfg: dict,
    output_path: Path,
    template_file: str = "",
) -> str:
    """Render article data and images into a complete HTML file; returns its path and preview URL."""
    title = blog_data.get("title", "Untitled Blog Post")
    content_html = blog_data.get("content_html", "")
    excerpt = blog_data.get("excerpt", "")
    tags = blog_data.get("tags", [])

    primary_color = merchant_cfg.get("brand_color_primary", "#1a1a2e")
    accent_color = merchant_cfg.get("brand_color_accent", "#e94560")
    store_name = merchant_cfg.get("store_name", "Blog")
    website = merchant_cfg.get("website", "#")

    image_alts = blog_data.get("image_alts", {})

    for slot, img_path in image_paths.items():
        placeholder = f"<!-- BLOG_IMAGE:{slot} -->"
        if img_path and Path(img_path).exists():
            data_uri = _image_to_data_uri(Path(img_path))
            alt = image_alts.get(slot, f"{title} - {slot}")
            loading = "eager" if slot in ("hero", "img_1") else "lazy"
            css_class = f"blog-image {slot}-image"
            replacement = f'<div class="{css_class}"><img src="{data_uri}" alt="{alt}" loading="{loading}"></div>'
            content_html = content_html.replace(placeholder, replacement, 1)
            content_html = content_html.replace(placeholder, "")
        else:
            content_html = content_html.replace(placeholder, "")

    content_html = re.sub(r"<!-- BLOG_IMAGE:\w+ -->", "", content_html)

    hero_uri = ""
    hero_bg_style = ""

    _existing = [s for s, p in image_paths.items() if p and Path(p).exists()]
    _first_body_slot = next((s for s in ("hero", "img_1") if s in _existing),
                            _existing[0] if _existing else None)

    _candidates = [s for s in reversed(_existing) if s != _first_body_slot]

    if not _candidates:
        if _existing:
            log.info("only %d image and it is the first body image -> hero keeps the brand gradient (no duplicate image)",
                     len(_existing))
    else:
        _slot = _candidates[0]
        try:
            _rel = os.path.relpath(Path(image_paths[_slot]), output_path.parent).replace("\\", "/")
            hero_bg_style = f"background-image: url('{quote(_rel)}');"
            log.info("hero background uses slot '%s' (first body image is '%s', excluded)", _slot, _first_body_slot)
        except ValueError:
            log.warning("hero image and HTML are on different drives, no relative path possible; using the brand gradient")

    fake_img_pattern = re.compile(r'<img\s+[^>]*src="(/images/[^"]+)"[^>]*/?\s*>')
    content_html, fake_count = fake_img_pattern.subn("", content_html)
    if fake_count:
        log.warning("safety net: removed %d fake <img> tags invented by the Copywriter", fake_count)

    def _strip_emoji_from_headings(html: str) -> str:
        import re as _re
        emoji_pattern = _re.compile(
            "[\U0001F300-\U0001F9FF"
            "\U00002702-\U000027B0"
            "\U0000FE00-\U0000FE0F"
            "\U0000200D"
            "\U000024C2-\U0001F251"
            "]+", flags=_re.UNICODE
        )
        def _clean_heading(m):
            tag = m.group(1)
            attrs = m.group(2)
            content = emoji_pattern.sub("", m.group(3)).strip()
            return f"<{tag}{attrs}>{content}</{tag}>"
        html = _re.sub(r"<(h[23])([^>]*)>(.*?)</\1>", _clean_heading, html)
        return html

    content_html = _strip_emoji_from_headings(content_html)

    tags_html = "".join(f'<span class="tag">{tag}</span>' for tag in tags)

    merchant_id = merchant_cfg.get("merchant_id", "")
    if template_file:
        from services.template_selector import get_template_path
        template_path = get_template_path(template_file, merchant_id=merchant_id)
    else:
        merchant_tpl = cfg.MERCHANTS_DIR / merchant_id / "templates" / "blog_template.html"
        template_path = merchant_tpl if merchant_tpl.exists() else cfg.TEMPLATES_DIR / "blog_template.html"

    if template_path.exists():
        template = template_path.read_text(encoding="utf-8")
    else:
        log.warning("HTML template not found: %s, using the built-in template", template_path)
        template = _FALLBACK_TEMPLATE

    seo_slug = blog_data.get("seo_slug", "blog-post")
    canonical_url = f"{website.rstrip('/')}/blog/{seo_slug}/"
    today = date.today()
    date_iso = today.isoformat()
    date_display = today.strftime("%B %d, %Y")
    word_count = len(re.sub(r"<[^>]+>", "", content_html).split())
    reading_time = str(max(1, math.ceil(word_count / 238)))

    html = template.replace("{{TITLE}}", title)
    html = html.replace("{{EXCERPT}}", excerpt)
    html = html.replace("{{CONTENT}}", content_html)
    html = html.replace("{{TAGS}}", tags_html)
    html = html.replace("{{HERO_IMAGE}}", hero_uri)
    html = html.replace("{{HERO_BG_STYLE}}", hero_bg_style)
    html = html.replace("{{STORE_NAME}}", store_name)
    html = html.replace("{{WEBSITE}}", website)
    html = html.replace("{{PRIMARY_COLOR}}", primary_color)
    html = html.replace("{{ACCENT_COLOR}}", accent_color)
    html = html.replace("{{CANONICAL_URL}}", canonical_url)
    html = html.replace("{{DATE_ISO}}", date_iso)
    html = html.replace("{{DATE_DISPLAY}}", date_display)
    html = html.replace("{{READING_TIME}}", reading_time)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)

    base_url = cfg.PREVIEW_BASE_URL.rstrip("/")
    merchant_id = merchant_cfg.get("merchant_id", "")
    relative_path = f"/{merchant_id}/{output_path.name}"
    preview_url = f"{base_url}{relative_path}"

    log.info("HTML saved: %s -> %s", output_path, preview_url)
    return preview_url


def start_preview_server() -> None:
    """Start the static preview server in a background thread, once."""
    global _server_started

    with _server_lock:
        if _server_started:
            return
        _server_started = True

    host = cfg.PREVIEW_HOST
    port = cfg.PREVIEW_PORT
    serve_dir = str(cfg.OUTPUT_DIR)

    handler = partial(SimpleHTTPRequestHandler, directory=serve_dir)

    def _run():
        try:
            server = HTTPServer((host, port), handler)
            log.info("preview server started: http://%s:%d (serving %s)", host, port, serve_dir)
            server.serve_forever()
        except Exception as exc:
            log.error("preview server failed to start: %s", exc)

    thread = threading.Thread(target=_run, daemon=True, name="preview-server")
    thread.start()


_FALLBACK_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{TITLE}} — {{STORE_NAME}}</title>
    <meta name="description" content="{{EXCERPT}}">
    <style>
        body { font-family: system-ui, sans-serif; max-width: 800px; margin: 0 auto; padding: 20px; }
        h1 { font-size: 2em; }
        img { max-width: 100%; border-radius: 8px; }
        .tag { background: #eee; padding: 4px 12px; border-radius: 20px; margin-right: 8px; font-size: 0.85em; }
    </style>
</head>
<body>
    <h1>{{TITLE}}</h1>
    <p><em>{{EXCERPT}}</em></p>
    <div>{{CONTENT}}</div>
    <div style="margin-top:20px">{{TAGS}}</div>
</body>
</html>"""
