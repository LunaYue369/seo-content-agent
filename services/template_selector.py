"""Picks an HTML template and a content layout per article from the merchant's own folders."""

import logging
import random
from pathlib import Path

import config as cfg

log = logging.getLogger(__name__)

_layout_cache: dict[str, list[dict]] = {}

_template_cache: dict[str, list[dict]] = {}

_TEMPLATE_NAMES: dict[str, str] = {
    "blog_template.html": "Classic",
    "blog_template_magazine.html": "Magazine",
    "blog_template_minimal.html": "Minimal",
}


def _load_layouts(merchant_id: str) -> list[dict]:
    if merchant_id in _layout_cache:
        return _layout_cache[merchant_id]

    layouts_dir = cfg.MERCHANTS_DIR / merchant_id / "layouts"
    if not layouts_dir.is_dir():
        log.warning("[%s] layouts directory not found: %s", merchant_id, layouts_dir)
        return []

    layouts = []
    for md_file in sorted(layouts_dir.glob("*.md")):
        content = md_file.read_text(encoding="utf-8").strip()
        if not content:
            continue

        name = md_file.stem

        first_line = content.split("\n")[0].strip()
        if first_line.startswith("# "):
            label = first_line[2:].strip()
        else:
            label = name

        layouts.append({
            "name": name,
            "label": label,
            "prompt": content,
        })
        log.info("[%s] layout loaded: %s (%s)", merchant_id, label, name)

    _layout_cache[merchant_id] = layouts
    log.info("[%s] layouts loaded: %d", merchant_id, len(layouts))
    return layouts


def _load_merchant_templates(merchant_id: str) -> list[dict]:
    if merchant_id in _template_cache:
        return _template_cache[merchant_id]

    templates_dir = cfg.MERCHANTS_DIR / merchant_id / "templates"
    if not templates_dir.is_dir():
        log.warning("[%s] templates directory not found: %s", merchant_id, templates_dir)
        return []

    templates = []
    for html_file in sorted(templates_dir.glob("*.html")):
        filename = html_file.name
        name = _TEMPLATE_NAMES.get(filename, filename.replace(".html", "").replace("_", " "))
        templates.append({"name": name, "file": filename})
        log.info("[%s] template loaded: %s (%s)", merchant_id, name, filename)

    _template_cache[merchant_id] = templates
    log.info("[%s] templates loaded: %d", merchant_id, len(templates))
    return templates


def pick_template_and_layout(
    merchant_id: str,
    merchant_cfg: dict | None = None,
    exclude_template: str | None = None,
    exclude_layout: str | None = None,
) -> dict:
    """Pick one template and one layout at random for variety."""
    all_templates = _load_merchant_templates(merchant_id)
    if not all_templates:
        log.warning("[%s] no template files, using the default template", merchant_id)
        all_templates = [{"name": "Classic", "file": "blog_template.html"}]

    available_templates = [
        t for t in all_templates if t["file"] != exclude_template
    ] or all_templates
    chosen_template = random.choice(available_templates)

    all_layouts = _load_layouts(merchant_id)
    if not all_layouts:
        log.warning("[%s] no layout files, the Copywriter writes freely", merchant_id)
        return {
            "template_file": chosen_template["file"],
            "template_name": chosen_template["name"],
            "layout_name": "",
            "layout_label": "Free form",
            "layout_prompt": "",
        }

    available_layouts = [
        l for l in all_layouts if l["name"] != exclude_layout
    ] or all_layouts
    chosen_layout = random.choice(available_layouts)

    result = {
        "template_file": chosen_template["file"],
        "template_name": chosen_template["name"],
        "layout_name": chosen_layout["name"],
        "layout_label": chosen_layout["label"],
        "layout_prompt": chosen_layout["prompt"],
    }

    log.info(
        "[%s] picked template: %s (%s) | layout: %s (%s)",
        merchant_id,
        chosen_template["name"], chosen_template["file"],
        chosen_layout["label"], chosen_layout["name"],
    )

    return result


def get_template_path(template_file: str, merchant_id: str | None = None) -> Path:
    """The full path of a template file, preferring the merchant's folder."""
    if merchant_id:
        merchant_path = cfg.MERCHANTS_DIR / merchant_id / "templates" / template_file
        if merchant_path.exists():
            return merchant_path

    shared_path = cfg.TEMPLATES_DIR / template_file
    if shared_path.exists():
        log.warning("[%s] merchant template not found, falling back to the shared one: %s", merchant_id, template_file)
        return shared_path

    log.warning("template file not found: %s, falling back to the default", template_file)
    default = cfg.MERCHANTS_DIR / (merchant_id or "") / "templates" / "blog_template.html"
    if default.exists():
        return default
    return cfg.TEMPLATES_DIR / "blog_template.html"


