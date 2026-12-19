import re
from pathlib import Path

import pytest

from pipeline.preview_server import render_blog_html

MCFG = {
    "merchant_id": "kestrel_bikes",
    "store_name": "Kestrel Bike Works",
    "website": "https://kestrelbikes.example/",
    "brand_color_primary": "#1a1a2e",
    "brand_color_accent": "#e94560",
}

_FAKE_PNG = bytes.fromhex("89504e470d0a1a0a")


def _blog(slots: list[str]) -> dict:
    body = "<p>Opening paragraph.</p>"
    for s in slots:
        body += f"<!-- BLOG_IMAGE:{s} --><p>Section text for {s}.</p>"
    return {
        "title": "Hero Selection Test",
        "content_html": body,
        "excerpt": "x" * 155,
        "tags": ["a"],
        "seo_slug": "hero-selection-test",
        "image_alts": {s: f"alt for {s}" for s in slots},
    }


def _make_images(tmp_path: Path, slots: list[str]) -> dict[str, Path]:
    out = {}
    for s in slots:
        p = tmp_path / f"img_test_{s}.png"
        p.write_bytes(_FAKE_PNG)
        out[s] = p
    return out


def _render(tmp_path: Path, slots: list[str], template: str = "blog_template_minimal.html") -> str:
    imgs = _make_images(tmp_path, slots)
    out = tmp_path / "preview.html"
    render_blog_html(
        blog_data=_blog(slots), image_paths=imgs, merchant_cfg=MCFG,
        output_path=out, template_file=template,
    )
    return out.read_text(encoding="utf-8")


def _hero_bg(html: str) -> str:
    m = re.search(r'class="hero-photo" style="([^"]*)"', html)
    return m.group(1) if m else None


def _body_image_order(html: str) -> list[str]:
    return re.findall(r'<div class="blog-image [^"]*"><img src="[^"]*" alt="([^"]*)"', html)


def test_hero_bg_is_not_the_first_body_image(tmp_path):
    html = _render(tmp_path, ["hero", "mid", "end"])
    style = _hero_bg(html)
    assert style, "with three images the hero should have a background image"
    assert "img_test_hero.png" not in style, "the hero background must not reuse the first body image"
    assert "img_test_end.png" in style

    assert _body_image_order(html)[0] == "alt for hero"


def test_hero_bg_prefers_the_last_image(tmp_path):
    html = _render(tmp_path, ["img_1", "img_2", "img_3", "img_4"])
    style = _hero_bg(html)
    assert "img_test_img_4.png" in style
    assert "img_test_img_1.png" not in style


def test_two_images_uses_the_second_one(tmp_path):
    html = _render(tmp_path, ["hero", "end"])
    style = _hero_bg(html)
    assert "img_test_end.png" in style
    assert "img_test_hero.png" not in style


def test_single_image_falls_back_to_gradient(tmp_path):
    html = _render(tmp_path, ["hero"])
    assert _hero_bg(html) == "", "with a single image the hero background should be empty (gradient fallback)"
    hero_bg_rule = re.search(r"\.hero-bg \{[^}]*\}", html).group(0)
    assert "linear-gradient" in hero_bg_rule
    assert _body_image_order(html) == ["alt for hero"]


def test_no_images_produces_empty_style_not_empty_url(tmp_path):
    out = tmp_path / "preview.html"
    render_blog_html(blog_data=_blog([]), image_paths={}, merchant_cfg=MCFG,
                     output_path=out, template_file="blog_template_minimal.html")
    html = out.read_text(encoding="utf-8")
    assert _hero_bg(html) == ""
    stripped = re.sub(r"/\*.*?\*/", "", html, flags=re.S)
    stripped = re.sub(r"<!--.*?-->", "", stripped, flags=re.S)
    assert "url('')" not in stripped


def test_missing_image_file_is_ignored(tmp_path):
    imgs = _make_images(tmp_path, ["hero", "end"])
    imgs["mid"] = tmp_path / "never_created.png"
    out = tmp_path / "preview.html"
    render_blog_html(blog_data=_blog(["hero", "mid", "end"]), image_paths=imgs,
                     merchant_cfg=MCFG, output_path=out,
                     template_file="blog_template_minimal.html")
    html = out.read_text(encoding="utf-8")
    assert "never_created.png" not in html
    assert "img_test_end.png" in _hero_bg(html)
    assert "BLOG_IMAGE" not in html, "placeholders of missing images must be removed, not left in the body"


@pytest.mark.parametrize("template", [
    "blog_template.html",
    "blog_template_minimal.html",
    "blog_template_magazine.html",
])
def test_all_three_templates_wire_the_hero_photo(tmp_path, template):
    html = _render(tmp_path, ["hero", "mid", "end"], template=template)
    assert 'class="hero-photo"' in html, f"{template} has no photo layer"
    assert "img_test_end.png" in _hero_bg(html), f"{template} does not use the token"
    assert "{{HERO_BG_STYLE}}" not in html, f"the token in {template} was not replaced"
