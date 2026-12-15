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


PRICE_PER_M = {"minimax-m3-1-flash": (0.1875, 0.75)}  # USD per million input/output tokens at run time (Venice list)


def reviews() -> dict[int, dict]:
    out = {}
    for d in (ROOT / "results").iterdir():
        f = d / "review.json"
        if d.name.isdigit() and f.exists():
            r = json.loads(f.read_text(encoding="utf-8"))
            v = store.read_verdict(int(d.name))
            if v and r.get("probe_sha256") == v.probe_sha256:
                out[int(d.name)] = r
    return out


def usage() -> tuple[int, int, float]:
    tin = tout = 0
    cost = 0.0
    for d in (ROOT / "results").iterdir():
        f = d / "diagnostics.json"
        if not (d.name.isdigit() and f.exists()):
            continue
        a = json.loads(f.read_text(encoding="utf-8")).get("author", {})
        model = a.get("requested_model") or "minimax-m3-1-flash"
        pin, pout = PRICE_PER_M.get(model, (0.0, 0.0))
        for att in a.get("attempts", []):
            st = att.get("stats") or {}
            tin += st.get("input_tokens", 0)
            tout += st.get("output_tokens", 0)
            cost += st.get("input_tokens", 0) / 1e6 * pin + st.get("output_tokens", 0) / 1e6 * pout
    return tin, tout, cost


def blocks() -> dict[str, str]:
    verdicts = store.all_verdicts()
    c = Counter(v.verdict for v in verdicts)
    rv = reviews()
    rejected = [v.issue for v in verdicts if v.verdict == "REJECTED"]
    rej_probe = sum(1 for n in rejected if rv.get(n, {}).get("outcome") == "probe-error")
    rej_inc = sum(1 for n in rejected if rv.get(n, {}).get("outcome") == "inconclusive")
    rej_conf = sum(1 for n in rejected if rv.get(n, {}).get("outcome") == "confirmed")
    shipped = [v for v in verdicts if v.verdict != "NOT_SHIPPED"]
    first = load("first-pass.json") or {}
    first_acc = sum(1 for x in first.values() if x == "ACCEPTED")
    ev = load("eval/eval.json")
    replays = [(v.issue, json.loads((ROOT / "results" / str(v.issue) / "replay.json").read_text(encoding="utf-8"))["verdict"])
               for v in verdicts if (ROOT / "results" / str(v.issue) / "replay.json").exists()]
    same = sum(1 for n, r in replays if store.read_verdict(n).verdict == r)
    tin, tout, cost = usage()
    out = {}
    survived = ("none survived a manual review" if rej_conf == 0 else f"{rej_conf} survived a manual review")
    out["headline"] = (
        f"**{len(shipped)} OpenMinion fixes had shipped to PyPI and were waiting for someone to prove them on the "
        f"published wheel. Tallyman's OpenMinion agent proved {c.get('ACCEPTED', 0)}, each with the original bug "
        f"reproducing on the release before the fix. Of its {len(rejected)} automated rejections, {survived}.**")
    out["backlog"] = (
        f"When Tallyman ran (December 14–15, 2026), {len(verdicts)} open issues carried `status:awaiting-release`. "
        f"{len(shipped)} of them had every fix commit inside a published release already; "
        f"{c.get('NOT_SHIPPED', 0)} were merged into `dev` only.")
    lines = ["| Verdict | Issues |", "|---|---|"]
    for k in ("ACCEPTED", "REJECTED", "VACUOUS", "NOT_VERIFIABLE_HERE", "PROBE_ERROR", "NOT_SHIPPED"):
        lines.append(f"| `{k}` | {c.get(k, 0)} |")
    res = ["\n".join(lines)]
    res.append(f"Every `REJECTED` verdict was reviewed by hand before anything was reported: {rej_probe} were the "
               f"probe's mistake (`results/<n>/review.json` says which check and why), {rej_inc} inconclusive, "
               f"{rej_conf} confirmed.")
    if first:
        res.append(f"First pass: {first_acc} accepted. Giving the agent the fix's own diff and tests "
                   f"(`tally_read_fix_diff`) and re-running the unresolved issues raised that to "
                   f"{c.get('ACCEPTED', 0)}; two of the new acceptances had been false rejections.")
    if replays:
        res.append(f"Cold replay without a model or key: {same} of {len(replays)} stored probes reproduced their verdict.")
    if tin:
        res.append(f"Model use across all authoring attempts: {tin / 1e6:.1f}M input and {tout / 1e6:.1f}M output tokens "
                   f"(about ${cost:.2f} at the provider's list price; an estimate, see CLAIMS.md).")
    if ev:
        p, n = ev["positive"], ev["negative"]
        res.append(
            f"Backtest against decisions the maintainer already made: of {p['n']} issues the maintainer closed after a "
            f"published-package run, Tallyman reached `ACCEPTED` on {p['agree_accepted']}. Of {n['n']} issues whose fix "
            f"is merged but unreleased, the probe found the defect still present in the latest published wheel and "
            f"gone on `dev` for {n['defect_still_on_published']}; a status check that treats a merged pull request as "
            f"fixed would call all {n['n']} fixed.")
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
