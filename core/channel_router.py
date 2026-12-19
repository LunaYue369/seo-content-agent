"""Parses the auto commands sent in a merchant's Slack channel."""

import logging
import re
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass
class AutoCommand:
    """A parsed auto command."""
    action: str
    count: int
    times: list[str]


_TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")


def parse_auto_command(text: str) -> AutoCommand | None:
    """Parse "auto N", "auto on <times>", "auto off" and "auto status"."""
    text = text.strip().lower()

    if not text.startswith("auto"):
        return None

    parts = text.split()

    if len(parts) == 1:
        return None

    second = parts[1]

    if second.isdigit():
        count = int(second)
        return AutoCommand(action="generate", count=count, times=[])

    if second == "on":
        times = []
        for part in parts[2:]:
            if _TIME_RE.match(part):
                h, m = part.split(":")
                times.append(f"{int(h):02d}:{m}")
        return AutoCommand(action="schedule_on", count=0, times=times)

    if second == "off":
        return AutoCommand(action="schedule_off", count=0, times=[])

    if second == "status":
        return AutoCommand(action="status", count=0, times=[])

    log.warning("unknown auto subcommand: %s", text)
    return None
