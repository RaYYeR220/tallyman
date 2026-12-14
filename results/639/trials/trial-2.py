#!/usr/bin/env python3
"""Trial 2: locate the explicit-denial classification surface (diff-friendly)."""
import json, os, re, inspect
import openminion

ROOT = os.path.dirname(os.path.abspath(inspect.getfile(openminion)))

def rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")

def pyfiles():
    for dp, dn, fn in os.walk(ROOT):
        for f in fn:
            if f.endswith(".py"):
                yield os.path.join(dp, f)

def gscope(sub, pat, limit=14, maxlen=210):
    rx = re.compile(pat)
    out = []
    for p in sorted(pyfiles()):
        r = rel(p)
        if sub and not r.startswith(sub):
            continue
        try:
            lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
        except Exception:
            continue
        for i, l in enumerate(lines, 1):
            if rx.search(l):
                out.append("%s:%d:%s" % (r.replace("openminion/", ""), i, l.strip()[:80]))
                if len(out) >= limit:
                    return " || ".join(out)[:maxlen]
    return (" || ".join(out) if out else "NO MATCH")[:maxlen]

def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as exc:
        ok, obs = False, "EXC %s: %s" % (type(exc).__name__, exc)
    obs = str(obs)
    if len(obs) > 300:
        obs = obs[:297] + "..."
    print("CHECK " + json.dumps({"id": cid, "claim": claim, "pass": bool(ok),
                                 "observed": obs, "bug_specific": bool(bug_specific),
                                 "scope": scope}, ensure_ascii=False), flush=True)

# d1: definitions in modules/tool/executor.py mentioning denial/state/execute
check("d1", "Definitions in modules/tool/executor.py that decide denial vs error state.",
      lambda: (True, gscope("modules/tool/executor.py", r"^\s*def .*(deni|state|execute|policy|budget)", 14, 250)))

# d2: every place assigning the literal denied state/status
check("d2", "Places in the package that assign the literal denied state to a tool result.",
      lambda: (True, gscope("", r"state\s*=\s*[\"']denied|status\s*=\s*[\"']denied", 14, 250)))

# d3: denied occurrences inside the tool executor module
check("d3", "Occurrences of the token denied inside modules/tool/executor.py.",
      lambda: (True, gscope("modules/tool/executor.py", r"denied", 16, 250)))

# d4: denial reason codes / permission facts
check("d4", "Denial reason codes and permission facts used to classify explicit denials.",
      lambda: (True, gscope("", r"deny_reason|denial_reason|explicit_den|permission_denied|policy_denied", 14, 250)))

# d5: telemetry emission of tool completion status
check("d5", "Telemetry emission sites that carry a tool completion status into terminal telemetry.",
      lambda: (True, gscope("", r"\"tool\.completed\"|\"tool\.call\.completed\"", 14, 250)))

print("DONE")
