"""Loads each merchant's agent personas ("souls") from merchants/<id>/souls/*.md. There is no default persona."""

import logging
from pathlib import Path

log = logging.getLogger(__name__)

_soul_store: dict[str, dict[str, str]] = {}


def load_merchant_souls(merchant_id: str, souls_dir: Path) -> None:
    """Load and cache every persona file of one merchant; raises if a required one is missing."""
    if not souls_dir.is_dir():
        raise FileNotFoundError(f"merchant souls directory not found: {souls_dir}")

    souls: dict[str, str] = {}

    required_files = {
        "_shared": "_shared.md",
        "researcher": "researcher.md",
        "copywriter": "copywriter.md",
        "reviewer": "reviewer.md",
        "artist": "artist.md",
    }

    for soul_id, filename in required_files.items():
        md_path = souls_dir / filename
        if not md_path.exists():
            raise FileNotFoundError(
                f"merchant {merchant_id} is missing a required soul file: {md_path}"
            )
        souls[soul_id] = md_path.read_text(encoding="utf-8")
        log.info("[%s] loaded soul: %s (%d chars)", merchant_id, soul_id, len(souls[soul_id]))

    for md_file in souls_dir.glob("*.md"):
        agent_id = md_file.stem
        if agent_id not in souls:
            souls[agent_id] = md_file.read_text(encoding="utf-8")
            log.info("[%s] loaded extra soul: %s", merchant_id, agent_id)

    _soul_store[merchant_id] = souls
    log.info("[%s] souls loaded: %d", merchant_id, len(souls) - 1)


def get_shared(merchant_id: str) -> str:
    """The merchant's shared background text."""
    return _soul_store.get(merchant_id, {}).get("_shared", "")


def get_soul(merchant_id: str, agent_id: str) -> str:
    """The persona of one agent for one merchant."""
    return _soul_store.get(merchant_id, {}).get(agent_id, "")


def build_system_prompt(merchant_id: str, agent_id: str) -> str:
    """Shared background plus the agent's persona, as one system prompt."""
    parts = []
    shared = get_shared(merchant_id)
    if shared:
        parts.append(shared)
    soul = get_soul(merchant_id, agent_id)
    if soul:
        parts.append(soul)
    if not parts:
        raise ValueError(f"merchant {merchant_id} has no soul for agent {agent_id}")
    return "\n\n---\n\n".join(parts)
