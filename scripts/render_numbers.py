"""Render every number in README.md from results/ (nothing typed by hand).

python scripts/render_numbers.py            # rewrite the marked blocks in README.md
python scripts/render_numbers.py --check    # exit 1 if README.md is stale
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tallyman import store  # noqa: E402

BOARD_URL = "https://tallyman-board.vercel.app"


def load(name: str):
    p = ROOT / "results" / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def blocks() -> dict[str, str]:
    verdicts = store.all_verdicts()
    c = Counter(v.verdict for v in verdicts)
    shipped = [v for v in verdicts if v.verdict != "NOT_SHIPPED"]
    sweep, ev = load("sweep.json"), load("eval/eval.json")
    replays = [(v.issue, json.loads((ROOT / "results" / str(v.issue) / "replay.json").read_text(encoding="utf-8"))["verdict"])
               for v in verdicts if (ROOT / "results" / str(v.issue) / "replay.json").exists()]
    same = sum(1 for n, r in replays if store.read_verdict(n).verdict == r)
    out = {}
    out["headline"] = (
        f"**{len(shipped)} OpenMinion fixes had shipped to PyPI and were still waiting for someone to prove them on "
        f"the published wheel. Tallyman proved {c.get('ACCEPTED', 0)}, "
        f"found {c.get('REJECTED', 0)} that the published release does not satisfy, and flagged "
        f"{c.get('VACUOUS', 0)} probes that could not see the original bug.**")
    out["backlog"] = (
        f"When this sweep ran, {len(verdicts)} open issues carried `status:awaiting-release`; "
        f"{len(shipped)} of them had every fix commit inside a published release already, "
        f"and {c.get('NOT_SHIPPED', 0)} were merged into `dev` only.")
    lines = ["| Verdict | Issues |", "|---|---|"]
    for k in ("ACCEPTED", "REJECTED", "VACUOUS", "NOT_VERIFIABLE_HERE", "PROBE_ERROR", "NOT_SHIPPED"):
        lines.append(f"| `{k}` | {c.get(k, 0)} |")
    res = ["\n".join(lines)]
    if sweep:
        res.append(f"Sweep: {sweep['issues']} issues in {round(sweep['seconds'] / 60)} minutes"
                   + (f" with `{sweep['model']}`." if sweep.get("model") else "."))
    if replays:
        res.append(f"Cold replay without a model: {same} of {len(replays)} stored probes reproduced their verdict.")
    if ev:
        p, n = ev["positive"], ev["negative"]
        res.append(
            f"Backtest against the maintainer's own decisions: on {p['n']} issues the maintainer closed after a "
            f"published-package run, Tallyman reached `ACCEPTED` on {p['agree_accepted']}. On {n['n']} issues whose fix "
            f"is merged but unreleased, the probe found the defect still present in the latest published wheel for "
            f"{n['defect_still_on_published']} (and gone on `dev`). A status check that treats a merged pull request "
            f"as fixed calls all {n['n']} fixed.")
    res.append(f"The release board renders every verdict, check and report: {BOARD_URL}")
    out["results"] = "\n\n".join(res)
    return out


def render(text: str, data: dict[str, str]) -> str:
    for key, body in data.items():
        text = re.sub(rf"(<!-- numbers:{key} -->)(.*?)(<!-- /numbers:{key} -->)",
                      lambda m: f"{m.group(1)}\n{body}\n{m.group(3)}", text, flags=re.S)
    return text


if __name__ == "__main__":
    readme = ROOT / "README.md"
    old = readme.read_text(encoding="utf-8")
    new = render(old, blocks())
    if "--check" in sys.argv:
        sys.exit(0 if new == old else 1)
    readme.write_text(new, encoding="utf-8")
    print("README.md numbers rendered from results/")
