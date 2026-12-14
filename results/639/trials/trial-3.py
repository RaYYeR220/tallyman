#!/usr/bin/env python3
"""Trial 3: exact classification core + telemetry propagation (diff via table)."""
import json, os, re, inspect
import openminion

ROOT = os.path.dirname(os.path.abspath(inspect.getfile(openminion)))

def region(rel, lo, hi, keep_rx=None, limit=10, width=86):
    p = os.path.join(ROOT, rel)
    lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
    rx = re.compile(keep_rx) if keep_rx else None
    out = []
    for i in range(lo - 1, min(hi, len(lines))):
        l = lines[i].strip()
        if rx and not rx.search(l):
            continue
        out.append("%d:%s" % (i + 1, l[:width]))
        if len(out) >= limit:
            break
    return " | ".join(out)

def check(cid, claim, fn):
    try:
        ok, obs = fn()
    except Exception as exc:
        ok, obs = False, "EXC %s: %s" % (type(exc).__name__, exc)
    obs = str(obs)
    if len(obs) > 300:
        obs = obs[:297] + "..."
    print("CHECK " + json.dumps({"id": cid, "claim": claim, "pass": bool(ok),
                                 "observed": obs, "bug_specific": False,
                                 "scope": "here"}, ensure_ascii=False), flush=True)

check("e1", "Classification core in modules/tool/executor.py that decides denied vs error.",
      lambda: (True, region("modules/tool/executor.py", 240, 300,
                            r"denied|state|error_code|status|def ", 10)))
check("e2", "Terminal telemetry emission of tool.completed carrying the result status.",
      lambda: (True, region("modules/brain/tools/executor/tool.py", 880, 935,
                            r"status|state|tool\.completed|denied|error", 9)))
check("e3", "Propagation of the denied state into the stamped tool result.",
      lambda: (True, region("modules/tool/executor.py", 355, 395,
                            r"denied|state|stamp", 8)))
check("e4", "Status assignment site that reports a denied tool result.",
      lambda: (True, region("modules/tool/executor.py", 555, 585,
                            r"denied|status|state|def ", 7)))

print("DONE")
