"""Scans merchants/ at startup and maps each Slack channel to its merchant."""

import json
import logging
from pathlib import Path

import yaml

import config as cfg
from agents.soul_loader import load_merchant_souls

log = logging.getLogger(__name__)

_channel_map: dict[str, dict] = {}

_merchant_map: dict[str, dict] = {}


def load_all_merchants() -> None:
    """Load every merchant directory: merchant.json, seed keywords and personas."""
    merchants_dir = cfg.MERCHANTS_DIR

    if not merchants_dir.is_dir():
        raise FileNotFoundError(f"merchants directory not found: {merchants_dir}")

    loaded = 0
    for merchant_dir in sorted(merchants_dir.iterdir()):
        if not merchant_dir.is_dir():
            continue
        
        merchant_id = merchant_dir.name

        config_path = merchant_dir / "merchant.json"
        if not config_path.exists():
            log.warning("skipping %s: no merchant.json", merchant_id)
            continue

        with open(config_path, "r", encoding="utf-8") as f:
            merchant_cfg = json.load(f)

        targets_path = merchant_dir / "scrape_targets.yaml"
        if targets_path.exists():
            with open(targets_path, "r", encoding="utf-8") as f:
                merchant_cfg["scrape_targets"] = yaml.safe_load(f) or {}
        else:
            merchant_cfg["scrape_targets"] = {"seed_keywords": []}
            log.warning("[%s] no scrape_targets.yaml, seed keywords are empty", merchant_id)

        merchant_cfg["merchant_id"] = merchant_id
        merchant_cfg["merchant_dir"] = str(merchant_dir)

        output_dir = cfg.OUTPUT_DIR / merchant_id
        output_dir.mkdir(parents=True, exist_ok=True)
        merchant_cfg["output_dir"] = str(output_dir)

        souls_dir = merchant_dir / "souls"
        try:
            load_merchant_souls(merchant_id, souls_dir)
        except FileNotFoundError as e:
            log.error("skipping %s: incomplete soul files: %s", merchant_id, e)
            continue

        channel_id = merchant_cfg.get("slack_channel", "")
        if not channel_id:
            log.warning("[%s] no slack_channel configured, cannot receive commands", merchant_id)
        else:
            _channel_map[channel_id] = merchant_cfg

        _merchant_map[merchant_id] = merchant_cfg
        loaded += 1
        log.info("loaded merchant: %s -> channel %s", merchant_cfg.get("store_name", merchant_id), channel_id)

    if loaded == 0:
        raise RuntimeError("no valid merchant configuration was loaded; check the merchants/ directory")

    log.info("merchants loaded: %d merchants, %d channel mappings", loaded, len(_channel_map))


def get_merchant_by_channel(channel_id: str) -> dict | None:
    """The merchant config for a Slack channel id, or None."""
    return _channel_map.get(channel_id)


def get_merchant(merchant_id: str) -> dict | None:
    """The config of one merchant."""
    return _merchant_map.get(merchant_id)


def get_all_merchants() -> dict[str, dict]:
    """Every loaded merchant config."""
    return dict(_merchant_map)


def get_seed_keywords(merchant_id: str) -> list[str]:
    """The merchant's seed keywords for trend scraping."""
    cfg_data = _merchant_map.get(merchant_id, {})
    targets = cfg_data.get("scrape_targets", {})
    return targets.get("seed_keywords", [])
