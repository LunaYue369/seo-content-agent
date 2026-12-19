"""Cost attribution report from store/usage.json: by pipeline step and by model, for one session or all."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

USAGE_PATH = ROOT / "store" / "usage.json"


def _load() -> dict:
    if not USAGE_PATH.exists():
        print(f"Ledger file not found: {USAGE_PATH}\n(it appears after the first generation)")
        raise SystemExit(1)
    return json.loads(USAGE_PATH.read_text(encoding="utf-8"))


def _bar(share: float, width: int = 28) -> str:
    filled = int(round(share * width))
    return "#" * filled + "." * (width - filled)


def _report_records(title: str, records: list[dict]) -> None:
    if not records:
        print(f"\n{title}: no records")
        return

    total = sum(r.get("cost", 0.0) for r in records)
    tok_in = sum(r.get("prompt_tokens", 0) for r in records)
    tok_out = sum(r.get("completion_tokens", 0) for r in records)
    imgs = sum(r.get("image_count", 0) for r in records)

    print("\n" + "=" * 74)
    print(title)
    print("=" * 74)
    print(f"Total ${total:.4f}   |   tokens {tok_in:,} in / {tok_out:,} out   |   images {imgs}")

    by_agent: dict[str, dict] = defaultdict(lambda: {"cost": 0.0, "calls": 0, "model": set()})
    for r in records:
        a = by_agent[r.get("agent", "?")]
        a["cost"] += r.get("cost", 0.0)
        a["calls"] += 1
        a["model"].add(r.get("model", "?"))

    print("\nBy step (agent):")
    print(f"  {'step':22s} {'calls':>5s} {'cost':>9s} {'share':>7s}  {'model'}")
    for name, d in sorted(by_agent.items(), key=lambda kv: -kv[1]["cost"]):
        share = d["cost"] / total if total else 0
        models = ",".join(sorted(d["model"]))
        print(f"  {name:22s} {d['calls']:>4d} ${d['cost']:>8.4f} {share*100:>6.1f}%  {models}")
        print(f"  {'':22s} {'':>4s} {'':>9s} {'':>7s}  {_bar(share)}")

    by_model: dict[str, dict] = defaultdict(lambda: {"cost": 0.0, "calls": 0})
    for r in records:
        m = by_model[r.get("model", "?")]
        m["cost"] += r.get("cost", 0.0)
        m["calls"] += 1
    print("\nBy model:")
    for name, d in sorted(by_model.items(), key=lambda kv: -kv[1]["cost"]):
        share = d["cost"] / total if total else 0
        print(f"  {name:32s} {d['calls']:>3d} calls  ${d['cost']:>8.4f}  {share*100:>5.1f}%")


def main() -> None:
    """Parse arguments and print the report."""
    ap = argparse.ArgumentParser(description="Cost attribution report (data from store/usage.json)")
    ap.add_argument("--all", action="store_true", help="aggregate every session")
    ap.add_argument("--session", help="a session id")
    args = ap.parse_args()

    data = _load()
    if not isinstance(data, dict) or not data:
        print("The ledger is empty")
        return

    if args.all:
        records = [r for s in data.values() for r in (s.get("records") or [])]
        _report_records(f"All sessions ({len(data)} sessions)", records)
        return

    def _last_ts(s: dict) -> float:
        return max((r.get("timestamp", 0) for r in (s.get("records") or [])), default=0)

    key = args.session or max(data, key=lambda k: _last_ts(data[k]))
    if key not in data:
        print(f"Session {key} not found\nKnown: {', '.join(list(data)[-5:])}")
        raise SystemExit(1)
    sess = data[key]
    _report_records(
        f"session {key}   merchant {sess.get('merchant_id', '?')}",
        sess.get("records") or [],
    )


if __name__ == "__main__":
    main()
