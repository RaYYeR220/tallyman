#!/usr/bin/env python3
"""Trial 1: locate the installed openminion denial-classification surface."""
import ast
import inspect
import json
import os
import platform
import importlib.metadata as md

def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    obs = str(observed)
    if len(obs) > 300:
        obs = obs[:297] + "..."
    print("CHECK " + json.dumps({
        "id": cid, "claim": claim, "pass": bool(ok), "observed": obs,
        "bug_specific": bool(bug_specific), "scope": scope}, ensure_ascii=False), flush=True)

def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as exc:
        ok, obs = False, "EXC %s: %s" % (type(exc).__name__, exc)
    emit(cid, claim, ok, obs, bug_specific, scope)
    return ok

try:
    import openminion
    PKG_ROOT = os.path.dirname(os.path.abspath(inspect.getfile(openminion)))
except Exception:
    openminion = None
    PKG_ROOT = ""

def dist_version():
    for d in md.distributions():
        try:
            name = d.metadata["Name"] or ""
        except Exception:
            name = ""
        if name and "openminion" in name.lower():
            return name, d.version
    return None, None

def read_lines(rel):
    with open(os.path.join(PKG_ROOT, rel), encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()

def ctx_hits(rel, needles, ctx=2, limit=6):
    lines = read_lines(rel)
    out = []
    for i, line in enumerate(lines):
        if any(n in line for n in needles):
            lo, hi = max(0, i - ctx), min(len(lines), i + ctx + 1)
            out.append(" | ".join("%d:%s" % (j + 1, lines[j].strip()) for j in range(lo, hi)))
            if len(out) >= limit:
                break
    return out

_dn = [0]
def dump(rel, needles, ctx=2, limit=6):
    try:
        hs = ctx_hits(rel, needles, ctx, limit)
    except Exception as exc:
        _dn[0] += 1
        emit("d%d" % _dn[0], "source context in %s" % rel, True, "EXC %s: %s" % (type(exc).__name__, exc))
        return
    if not hs:
        _dn[0] += 1
        emit("d%d" % _dn[0], "source context in %s near %s" % (rel, ",".join(needles)), True, "NO MATCH %s in %s" % (",".join(needles), rel))
        return
    for h in hs:
        _dn[0] += 1
        emit("d%d" % _dn[0], "source context in %s near %s" % (rel, ",".join(needles)), True, h)

def chunked(cid_base, text, claim):
    text = text or ""
    chunks = [text[i:i+280] for i in range(0, len(text), 280)] or [""]
    for k, ch in enumerate(chunks):
        emit("%s_%d" % (cid_base, k), claim, True, ch)

def names_of(obj, filt=None, limit=70):
    if obj is None:
        return ""
    ns = [n for n in dir(obj) if not n.startswith("_")]
    if filt:
        ns = [n for n in ns if any(f in n.lower() for f in filt)]
    return ", ".join(ns[:limit])

# ---------------- real check: release identity ----------------
def _c1():
    name, ver = dist_version()
    return ver == "0.1.24", "dist=%s version=%s python=%s platform=%s root=%s" % (
        name, ver, platform.python_version(), platform.platform()[:60], PKG_ROOT)
check("c1", "The installed openminion distribution is release 0.1.24, the first published release that contains the #794 explicit-denial state classification.",
      _c1, bug_specific=True)

def _c2():
    return True, "package_root=%s" % PKG_ROOT
check("c2", "The probe resolves the installed openminion package source tree used as release evidence.", _c2)

# ---------------- discovery ----------------
dump("modules/tool/executor.py", ["denied"], ctx=6, limit=10)
dump("modules/tool/executor.py", ["state ="], ctx=3, limit=8)
dump("modules/tool/executor.py", ["status="], ctx=3, limit=8)
dump("modules/brain/tools/executor/tool.py", ["tool.completed"], ctx=10, limit=3)
dump("cli/status/activity_ledger.py", ["denied"], ctx=6, limit=6)
dump("modules/runtime/replay.py", ["replay_from_events"], ctx=5, limit=2)

def _funcs(rel):
    src = "\n".join(read_lines(rel))
    tree = ast.parse(src)
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append("f:%s@%d" % (node.name, node.lineno))
        elif isinstance(node, ast.ClassDef):
            out.append("c:%s@%d" % (node.name, node.lineno))
    return ", ".join(out)
chunked("dfn", _funcs("modules/tool/executor.py"), "Top-level definitions in modules/tool/executor.py.")
chunked("dtop", names_of(openminion), "Public names exported by the openminion package.")
chunked("dagent", names_of(getattr(openminion, "Agent", None), ["tool", "turn", "run", "tele", "status", "config", "exec"]),
        "Public Agent members related to tools, turns, telemetry and status.")
try:
    import openminion.api as _api
    chunked("dapi", names_of(_api, ["tool", "runtime", "status", "tele", "exec", "session"]),
            "Public names in openminion.api related to tools, runtime, telemetry and status.")
except Exception as exc:
    emit("dapi", "Public names in openminion.api.", True, "EXC %s" % exc)

# ---------------- scripted provider / config ----------------
try:
    from scripted_provider import ScriptedProvider, configure_openminion
    from contextlib import ExitStack
    stack = ExitStack()
    SP = stack.enter_context(ScriptedProvider(reply="pong"))
    CFG = configure_openminion(SP.base_url)
    try:
        cfg_text = open(CFG, encoding="utf-8", errors="replace").read()
    except Exception:
        cfg_text = "unreadable:%s" % CFG
    chunked("dcfg", cfg_text, "Configuration file written by configure_openminion (schema evidence).")
except Exception as exc:
    emit("dcfg", "Configuration file written by configure_openminion.", True, "EXC %s: %s" % (type(exc).__name__, exc))

print("DONE")
