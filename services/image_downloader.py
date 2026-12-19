"""Downloads images that users upload in Slack so they can be used in an article."""

import logging
from datetime import datetime
from pathlib import Path

import requests

import config as cfg

log = logging.getLogger(__name__)

UPLOAD_DIR = cfg.OUTPUT_DIR / "uploads"


def download_slack_file(url: str, filename: str, token: str) -> str | None:
    """Download one Slack file to local storage; returns the path or None."""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    local_name = f"{ts}_{filename}"
    local_path = UPLOAD_DIR / local_name

    try:
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        resp.raise_for_status()

        with open(local_path, "wb") as f:
            f.write(resp.content)

        log.info("Slack file downloaded: %s -> %s (%d bytes)", filename, local_path, len(resp.content))
        return str(local_path)

    except Exception as e:
        log.error("could not download Slack file %s: %s", filename, e)
        return None
