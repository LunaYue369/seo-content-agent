"""Publishes an article through the WordPress REST API: media upload, tags, image insertion, post creation."""

import os
import logging
import mimetypes
import re
from pathlib import Path

import requests

log = logging.getLogger(__name__)

_TIMEOUT = 30
_UPLOAD_TIMEOUT = 60


class WordPressPublisher:

    """WordPress REST client for one merchant. Credentials come from the environment."""
    def __init__(self, merchant_id: str, merchant_cfg: dict):
        self.merchant_id = merchant_id

        self.wp_url = merchant_cfg.get("wordpress_url", "").rstrip("/")
        if not self.wp_url:
            raise ValueError(f"[{merchant_id}] merchant.json has no wordpress_url")

        self.api_base = f"{self.wp_url}/wp-json/wp/v2"

        env_key = merchant_id.upper()
        self.wp_user = os.environ.get(f"WP_USER_{env_key}", "")
        self.wp_password = os.environ.get(f"WP_APP_PASSWORD_{env_key}", "")

        if not self.wp_user or not self.wp_password:
            raise ValueError(
                f"[{merchant_id}] WordPress credentials missing: set WP_USER_<MERCHANT_ID> and "
                f"WP_APP_PASSWORD_<MERCHANT_ID> in the environment"
            )

        self._auth = (self.wp_user, self.wp_password)

        log.info("[%s] WordPress publisher ready: %s", merchant_id, self.wp_url)


    def upload_image(self, image_path: Path, alt_text: str = "") -> dict:
        if not image_path or not image_path.exists():
            log.warning("[%s] image file not found: %s", self.merchant_id, image_path)
            return {"id": 0, "url": "", "success": False}

        filename = image_path.name
        mime_type = mimetypes.guess_type(filename)[0] or "image/png"

        try:
            with open(image_path, "rb") as f:
                image_data = f.read()

            headers = {
                "Content-Type": mime_type,
                "Content-Disposition": f'attachment; filename="{filename}"',
            }

            resp = requests.post(
                f"{self.api_base}/media",
                auth=self._auth,
                headers=headers,
                data=image_data,
                timeout=_UPLOAD_TIMEOUT,
            )
            resp.raise_for_status()

            media = resp.json()
            media_id = media.get("id", 0)
            media_url = media.get("source_url", "")

            if alt_text and media_id:
                try:
                    requests.post(
                        f"{self.api_base}/media/{media_id}",
                        auth=self._auth,
                        json={"alt_text": alt_text},
                        timeout=_TIMEOUT,
                    )
                except Exception:
                    pass

            log.info("[%s] image uploaded: %s -> ID=%d URL=%s",
                     self.merchant_id, filename, media_id, media_url)

            return {"id": media_id, "url": media_url, "success": True}

        except requests.RequestException as exc:
            log.error("[%s] image upload failed (%s): %s", self.merchant_id, filename, exc)
            return {"id": 0, "url": "", "success": False}


    def _get_or_create_tag(self, tag_name: str) -> int:
        try:
            resp = requests.get(
                f"{self.api_base}/tags",
                auth=self._auth,
                params={"search": tag_name, "per_page": 5},
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            tags = resp.json()

            for tag in tags:
                if tag.get("name", "").lower() == tag_name.lower():
                    return tag["id"]

            resp = requests.post(
                f"{self.api_base}/tags",
                auth=self._auth,
                json={"name": tag_name},
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            new_tag = resp.json()
            tag_id = new_tag.get("id", 0)
            log.info("[%s] tag created: %s -> ID=%d", self.merchant_id, tag_name, tag_id)
            return tag_id

        except requests.RequestException as exc:
            log.error("[%s] tag handling failed (%s): %s", self.merchant_id, tag_name, exc)
            return 0

    def _resolve_tags(self, tag_names: list[str]) -> list[int]:
        tag_ids = []
        for name in tag_names:
            name = name.strip()
            if not name:
                continue
            tag_id = self._get_or_create_tag(name)
            if tag_id:
                tag_ids.append(tag_id)
        return tag_ids


    @staticmethod
    def _insert_images(content_html: str, image_url_map: dict[str, str],
                       title: str = "", image_alts: dict[str, str] | None = None) -> str:
        alts = image_alts or {}

        inserted_count = 0
        for slot, wp_url in image_url_map.items():
            if not wp_url:
                continue

            if slot in ("hero", "mid", "end"):
                css_class = {"hero": "hero-inline", "mid": "mid-image", "end": "end-image"}[slot]
            else:
                css_class = f"{slot}-image"

            alt_text = alts.get(slot, f"{title} - {slot}" if title else "Blog post image")

            loading = "eager" if slot in ("hero", "img_1") else "lazy"

            placeholder = f"<!-- BLOG_IMAGE:{slot} -->"
            if placeholder in content_html:
                img_html = (
                    f'<div class="blog-image {css_class}">'
                    f'<img src="{wp_url}" alt="{alt_text}" loading="{loading}">'
                    f'</div>'
                )
                content_html = content_html.replace(placeholder, img_html, 1)
                inserted_count += 1
                continue

            if css_class:
                pattern = (
                    rf'(<div\s+class="blog-image\s+{re.escape(css_class)}">'
                    rf'\s*<img\s+src=")data:image/[^"]*(")'
                )
                replacement = rf'\g<1>{wp_url}\g<2>'
                new_html = re.sub(pattern, replacement, content_html, count=1)
                if new_html != content_html:
                    content_html = new_html
                    inserted_count += 1

        fake_img_pattern = re.compile(r'<img\s+[^>]*src="(/images/[^"]+)"[^>]*/?\s*>')
        if inserted_count > 0:
            content_html, fake_count = fake_img_pattern.subn("", content_html)
            if fake_count:
                log.warning("[%s] removed %d extra fake <img> tags (real images were inserted through placeholders)", "wp", fake_count)
        else:
            fake_matches = list(fake_img_pattern.finditer(content_html))
            if fake_matches:
                slots = list(image_url_map.keys())
                for i, match in enumerate(reversed(fake_matches)):
                    slot_idx = len(fake_matches) - 1 - i
                    if slot_idx < len(slots):
                        slot = slots[slot_idx]
                        wp_url = image_url_map[slot]
                        css_class = f"{slot}-image" if slot not in ("hero", "mid", "end") else {"hero": "hero-inline", "mid": "mid-image", "end": "end-image"}[slot]
                        alt_text = alts.get(slot, f"{title} - {slot}" if title else "Blog post image")
                        loading = "eager" if slot in ("hero", "img_1") else "lazy"
                        replacement = (
                            f'<div class="blog-image {css_class}">'
                            f'<img src="{wp_url}" alt="{alt_text}" loading="{loading}">'
                            f'</div>'
                        )
                    else:
                        replacement = ""
                    content_html = content_html[:match.start()] + replacement + content_html[match.end():]
                log.warning("[%s] safety net: replaced %d fake <img> tags with real images", "wp", len(fake_matches))

        return content_html


    def publish_blog(
        self,
        blog_data: dict,
        image_paths: dict[str, Path],
        status: str = "private",
    ) -> dict:
        title = blog_data.get("title", "Untitled")
        content_html = blog_data.get("content_html", "")
        excerpt = blog_data.get("excerpt", "")
        tags = blog_data.get("tags", [])
        seo_slug = blog_data.get("seo_slug", "")
        image_alts = blog_data.get("image_alts", {})

        log.info("[%s] publishing to WordPress: %s", self.merchant_id, title)

        log.info("[%s] Step 1: uploading images to the media library...", self.merchant_id)
        uploaded_images = {}
        image_url_map = {}

        for slot, img_path in image_paths.items():
            if not img_path:
                continue

            alt_text = image_alts.get(slot, f"{title} - {slot} image")
            result = self.upload_image(img_path, alt_text=alt_text)

            if result["success"]:
                uploaded_images[slot] = result
                image_url_map[slot] = result["url"]
            else:
                log.warning("[%s] %s image upload failed, skipped", self.merchant_id, slot)

        log.info("[%s] images uploaded: %d/%d", self.merchant_id, len(uploaded_images), len(image_paths))

        if image_url_map:
            content_html = self._insert_images(content_html, image_url_map, title, image_alts)
            log.info("[%s] Step 2: %d images inserted into the content", self.merchant_id, len(image_url_map))

        log.info("[%s] Step 3: resolving tags...", self.merchant_id)
        tag_ids = self._resolve_tags(tags)
        log.info("[%s] tags resolved: %d", self.merchant_id, len(tag_ids))

        if tags:
            tag_links = []
            for t in tags:
                tag_slug = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
                tag_url = f"{self.wp_url}/tag/{tag_slug}/"
                tag_links.append(
                    f'<a href="{tag_url}" rel="tag" style="display:inline-block;'
                    f'background:#f0f0f0;color:#333;padding:4px 14px;'
                    f'border-radius:20px;margin:4px 6px 4px 0;font-size:0.85em;'
                    f'text-decoration:none;">{t}</a>'
                )
            content_html += (
                f'\n<div style="margin-top:40px;padding-top:24px;'
                f'border-top:1px solid #e0e0e0;">{"".join(tag_links)}</div>'
            )

        log.info("[%s] Step 4: creating the post (status=%s)...", self.merchant_id, status)

        post_data = {
            "title": title,
            "content": content_html,
            "excerpt": excerpt,
            "slug": seo_slug,
            "status": status,
            "tags": tag_ids,
            "comment_status": "open",
            "ping_status": "open",
        }

        first_slot = next(iter(uploaded_images), None)
        if first_slot:
            post_data["featured_media"] = uploaded_images[first_slot]["id"]

        try:
            resp = requests.post(
                f"{self.api_base}/posts",
                auth=self._auth,
                json=post_data,
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()

            post = resp.json()
            post_id = post.get("id", 0)
            post_url = post.get("link", "")
            edit_url = f"{self.wp_url}/wp-admin/post.php?post={post_id}&action=edit"

            if post_id and uploaded_images:
                for slot, media_info in uploaded_images.items():
                    media_id = media_info.get("id", 0)
                    if media_id:
                        try:
                            requests.post(
                                f"{self.api_base}/media/{media_id}",
                                auth=self._auth,
                                json={"post": post_id},
                                timeout=_TIMEOUT,
                            )
                        except Exception:
                            pass

            log.info("[%s] post published: ID=%d URL=%s", self.merchant_id, post_id, post_url)

            image_names = {}
            for slot, img_path in image_paths.items():
                if img_path and slot in uploaded_images:
                    image_names[slot] = Path(img_path).name if hasattr(img_path, 'name') else str(img_path).split("/")[-1].split("\\")[-1]

            return {
                "success": True,
                "post_id": post_id,
                "post_url": post_url,
                "edit_url": edit_url,
                "status": status,
                "images_uploaded": len(uploaded_images),
                "image_names": image_names,
                "tags_count": len(tag_ids),
            }

        except requests.RequestException as exc:
            error_msg = str(exc)
            try:
                error_detail = exc.response.json()
                error_msg = error_detail.get("message", error_msg)
            except Exception:
                pass

            log.error("[%s] post publish failed: %s", self.merchant_id, error_msg)
            return {
                "success": False,
                "post_id": 0,
                "post_url": "",
                "edit_url": "",
                "error": error_msg,
            }


    def test_connection(self) -> dict:
        try:
            resp = requests.get(
                f"{self.api_base}/users/me",
                auth=self._auth,
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            user = resp.json()
            name = user.get("name", "Unknown")
            log.info("[%s] WordPress connection OK: %s", self.merchant_id, name)
            return {"success": True, "user": name}

        except requests.RequestException as exc:
            log.error("[%s] WordPress connection test failed: %s", self.merchant_id, exc)
            return {"success": False, "user": "", "error": str(exc)}
