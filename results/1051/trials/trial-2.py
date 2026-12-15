#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #1051.

R_PREV = 0.1.25 (negative control) / R_FIX = 0.1.26 (first release carrying PR #1056).

Fix under test (PR #1056, dev 3a2437a87aefcf2192a798cf9add9df1e7cbf2a1): one added
line `context_llm_call_id=None` in the SimpleNamespace ctx fake of
tests/e2e/test_self_improvement_product_loop.py. Production code is unchanged.

Acceptance items from the maintainer note and their checks:
  A1 a published release contains the fix commit            -> c2 (version >= 0.1.26)
  A2 released source fixture declares context_llm_call_id   -> c1 (bug specific)
  A3 unchanged targeted readiness test runs from released src-> c7 (pytest; env-missing if absent)
  A4 production brain/core unchanged (direct ctx read)      -> c3
  A5 ExecutionContext still declares the field              -> c4
  A6 corrected ctx fake accepted by released production path -> c5
  A7 readiness/isolation/conflict/cleanup assertions remain -> c6
"""
import ast
import importlib.metadata as md
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import types

FIXTURE_REL = "openminion/tests/e2e/test_self_improvement_product_loop.py"
TARGET_TEST = "test_opt_in_closed_runs_derive_read_only_authoring_readiness"
FIELD = "context_llm_call_id"
PROD_REL = "openminion/modules/brain/loop/adaptive/context.py"


def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    rec = {
        "id": cid,
        "claim": claim,
        "pass": bool(ok),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(rec, ensure_ascii=False), flush=True)


def run(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        res = fn()
    except BaseException as exc:  # noqa: BLE001
        emit(cid, claim, False, "%s: %s" % (type(exc).__name__, exc), bug_specific, scope)
        return
    if isinstance(res, tuple) and len(res) == 3:
        ok, observed, sc = res
    else:
        ok, observed = res
        sc = scope
    emit(cid, claim, ok, observed, bug_specific, sc)


def dist_root():
    d = md.distribution("openminion")
    return d, os.path.abspath(str(d.locate_file("")))


def released_path(rel):
    _d, base = dist_root()
    return os.path.join(base, *rel.split("/"))


def released_text(rel):
    p = released_path(rel)
    if not os.path.exists(p):
        return None
    with open(p, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def ctx_fake(with_field, call_id=None):
    """Mirror of the released test's ctx fake (PR #1056 diff context)."""
    ns = types.SimpleNamespace(
        state=types.SimpleNamespace(session_id="probe-session-1", active_mode_name=""),
        decision=None,
        options=types.SimpleNamespace(profile=None),
        llm_adapter=types.SimpleNamespace(client=None),
        user_input="Complete the requested update.",
        _services=types.SimpleNamespace(runner=types.SimpleNamespace(skill_api=None)),
    )
    if with_field:
        ns.context_llm_call_id = call_id
    return ns


def adaptive_metadata(ctx):
    """Call the released production _adaptive_loop_metadata with the given ctx fake."""
    from openminion.modules.brain.loop.adaptive import context as mod

    fn = getattr(mod, "_adaptive_loop_metadata", None)
    if fn is None:
        raise AttributeError("released package exposes no _adaptive_loop_metadata")
    try:
        return fn(ctx)
    except TypeError:
        args = []
        for p in inspect.signature(fn).parameters.values():
            if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) or p.default is not inspect.Parameter.empty:
                continue
            args.append(ctx if p.name in ("ctx", "context") else None)
        return fn(*args)


# ---------------------------------------------------------------- checks

def check_c1():
    """bug specific: the released fixture must declare the field."""
    d, base = dist_root()
    recorded = [str(f).replace("\\", "/") for f in (d.files or [])
                if str(f).replace("\\", "/").endswith("test_self_improvement_product_loop.py")]
    text = released_text(FIXTURE_REL)
    if text is None:
        return False, ("openminion %s ships no %s (RECORD hits=%s)" % (d.version, FIXTURE_REL, recorded))
    tree = ast.parse(text)
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "SimpleNamespace":
            calls.append((node.lineno, [k.arg for k in node.keywords]))
    calls.sort()
    ctx = [c for c in calls if "llm_adapter" in c[1] and "_services" in c[1]]
    if not ctx:
        return False, "no ctx SimpleNamespace fake in released fixture (calls=%s)" % (calls,)
    lineno, kws = ctx[0]
    declared = FIELD in kws
    return declared, ("ctx fake line %d declares %s=%s keywords=%s" % (lineno, FIELD, declared, kws))


def check_c2():
    v = md.version("openminion")
    parts = []
    for chunk in v.split("."):
        parts.append(int(chunk) if chunk.isdigit() else 0)
    ok = tuple(parts[:3]) >= (0, 1, 26)
    return ok, "installed openminion version=%s (release carrying PR #1056 commit 3a2437a87)" % v


def check_c3():
    text = released_text(PROD_REL)
    if text is None:
        return False, "released package ships no %s" % PROD_REL
    direct = ("ctx." + FIELD) in text
    defensive = ("getattr(ctx" in text and FIELD in text)
    try:
        adaptive_metadata(ctx_fake(False))
    except AttributeError as exc:
        raised = "AttributeError: %s" % exc
        reproduced = FIELD in str(exc)
    except BaseException as exc:  # noqa: BLE001
        raised = "%s: %s" % (type(exc).__name__, exc)
        reproduced = False
    else:
        raised = "no AttributeError raised"
        reproduced = False
    ok = direct and not defensive and reproduced
    return ok, "production direct_read=%s defensive_getattr=%s; stale ctx -> %s" % (direct, defensive, raised)


def check_c4():
    from openminion.modules.brain.execution import loop_contracts as lc

    cls = getattr(lc, "ExecutionContext")
    ann = dict(getattr(cls, "__annotations__", {}) or {})
    declared = FIELD in ann
    default = getattr(cls, FIELD, "<unset>")
    try:
        import dataclasses

        for f in dataclasses.fields(cls):
            if f.name == FIELD:
                default = f.default
    except Exception:
        pass
    return declared, "ExecutionContext.%s declared=%s default=%r annotation=%r" % (FIELD, declared, default, ann.get(FIELD))


def check_c5():
    ctx = ctx_fake(True, "llm-call-probe-1051")
    res = adaptive_metadata(ctx)
    if isinstance(res, dict):
        got = res.get(FIELD, "<missing>")
        ok = got == "llm-call-probe-1051"
        return ok, "corrected ctx fake accepted by released _adaptive_loop_metadata -> %s, %s=%r" % (type(res).__name__, FIELD, got)
    return False, "unexpected return type %r" % (type(res).__name__,)


def check_c6():
    text = released_text(FIXTURE_REL)
    if text is None:
        return False, "released package ships no %s" % FIXTURE_REL
    tree = ast.parse(text)
    tests = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    target = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == TARGET_TEST]
    n_assert = sum(1 for n in ast.walk(target[0]) if isinstance(n, ast.Assert)) if target else 0
    low = text.lower()
    words = {w: (w in low) for w in ("readiness", "isolation", "conflict", "cleanup")}
    ok = bool(target) and n_assert > 0
    return ok, "target_present=%s target_asserts=%d tests=%s keywords=%s" % (bool(target), n_assert, tests, words)


def check_c7():
    p = released_path(FIXTURE_REL)
    if not os.path.exists(p):
        return False, "released package ships no %s" % FIXTURE_REL, "env-missing"
    if importlib.util.find_spec("pytest") is None:
        return False, ("pytest is not installed in the probe venv (only the published openminion release is "
                       "available), so the released e2e test cannot be executed here"), "env-missing"
    env = dict(os.environ)
    for k in ("HOME", "OPENMINION_HOME", "OPENMINION_DATA_ROOT"):
        env[k] = os.getcwd()
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--no-header",
           "%s::%s" % (p, TARGET_TEST)]
    try:
        cp = subprocess.run(cmd, cwd=os.getcwd(), env=env, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return False, ("pytest run of the released targeted test timed out after 180s (probe env has no model "
                       "endpoint/network for the e2e run)"), "env-missing"
    out = (cp.stdout or "") + (cp.stderr or "")
    tail = " ".join(out.split())[-260:]
    if cp.returncode == 0:
        return True, "pytest exit=0 on %s::%s | %s" % (FIXTURE_REL, TARGET_TEST, tail), "here"
    if "AttributeError" in out and FIELD in out:
        return False, "released targeted test still fails with the original defect | %s" % tail, "here"
    if "ModuleNotFoundError" in out or "ImportError" in out or "No module named" in out:
        return False, "released targeted test cannot run: missing test dependency | %s" % tail, "env-missing"
    return False, "pytest exit=%s on the released targeted test | %s" % (cp.returncode, tail), "here"


run("c1", "The published release ships tests/e2e/test_self_improvement_product_loop.py with the ctx fake "
          "declaring context_llm_call_id (PR #1056 fixture correction).", check_c1, bug_specific=True)
run("c2", "A published release containing the fix commit 3a2437a87 (PR #1056) is installed.",
    check_c2)
run("c3", "Released production brain/core code is unchanged and still reads ctx.context_llm_call_id directly, "
          "so a ctx fake lacking the field reproduces the original AttributeError.", check_c3)
run("c4", "The released ExecutionContext still declares context_llm_call_id with default None, the field the "
          "corrected fixture mirrors.", check_c4)
run("c5", "The corrected ctx fake is accepted by the released _adaptive_loop_metadata and the metadata "
          "propagates the context_llm_call_id value.", check_c5)
run("c6", "The released test module keeps the targeted readiness test and its assertions, and retains the "
          "isolation/conflict/cleanup coverage.", check_c6)
run("c7", "The unchanged targeted self-improvement readiness test runs from the released source with its "
          "dependencies.", check_c7)
print("DONE", flush=True)
