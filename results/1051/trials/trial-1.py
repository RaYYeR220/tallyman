#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #1051 (R_PREV=0.1.25, R_FIX=0.1.26).

Fix under test: PR #1056 (dev 3a2437a87) adds `context_llm_call_id=None` to the
SimpleNamespace ctx fake built by tests/e2e/test_self_improvement_product_loop.py.
That PR changes a test fixture only; production brain/core code is unchanged.

Acceptance items from the maintainer note:
  1. identify a release containing the fix commit,
  2. verify the released source fixture declares the `context_llm_call_id` field,
  3. run the unchanged targeted self-improvement readiness test from that released
     source with its dependencies.
"""
import dataclasses
import importlib.metadata as md
import importlib.util
import inspect
import json
import os
import re
import site
import subprocess
import sys
import types

FIXTURE_NAME = "test_self_improvement_product_loop.py"
FIXTURE_REL = "tests/e2e/" + FIXTURE_NAME
TARGET_TEST = "test_opt_in_closed_runs_derive_read_only_authoring_readiness"
FIELD = "context_llm_call_id"


def emit(cid, claim, ok, observed, bug_specific, scope):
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
    except Exception as exc:  # noqa: BLE001
        emit(cid, claim, False, "%s: %s" % (type(exc).__name__, exc), bug_specific, scope)
        return
    if isinstance(res, tuple) and len(res) == 3:
        ok, observed, sc = res
    else:
        ok, observed = res
        sc = scope
    emit(cid, claim, ok, observed, bug_specific, sc)


def dist():
    return md.distribution("openminion")


def shipped_paths():
    try:
        return [str(f).replace("\\", "/") for f in (dist().files or [])]
    except Exception:
        return []


def site_dirs():
    dirs = set()
    for getter in (site.getsitepackages, site.getusersitepackages):
        try:
            for p in getter():
                dirs.add(os.path.abspath(p))
        except Exception:
            pass
    for p in sys.path:
        if p:
            low = os.path.abspath(p).lower()
            if "site-packages" in low or "dist-packages" in low:
                dirs.add(os.path.abspath(p))
    return sorted(d for d in dirs if os.path.isdir(d))


def find_fixture_files():
    """Every copy of the e2e test module reachable from the installed release."""
    hits = []
    try:
        d = dist()
        base = os.path.abspath(str(d.locate_file("")))
        for f in d.files or []:
            s = str(f).replace("\\", "/")
            if os.path.basename(s) == FIXTURE_NAME:
                hits.append(os.path.join(base, s.replace("/", os.sep)))
    except Exception:
        pass
    for base in site_dirs():
        for root, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x not in ("__pycache__", "node_modules", ".git")]
            if FIXTURE_NAME in files:
                hits.append(os.path.join(root, FIXTURE_NAME))
    seen, out = set(), []
    for h in hits:
        rp = os.path.realpath(h)
        if rp not in seen:
            seen.add(rp)
            out.append(rp)
    return sorted(out)


def fixture_block(path):
    """Text of the ctx SimpleNamespace(...) literal, or the whole file."""
    try:
        text = open(path, "r", encoding="utf-8", errors="replace").read()
    except Exception:
        return "", False
    m = re.search(r"ctx\s*=\s*SimpleNamespace\(", text)
    if not m:
        return text, TARGET_TEST in text
    start = text.index("(", m.start())
    depth = 0
    for j in range(start, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return text[m.start():j + 1], TARGET_TEST in text
    return text[m.start():], TARGET_TEST in text


def ctx_fake(with_field):
    """Mirror of the test's ctx fake (see PR #1056 diff context)."""
    ns = types.SimpleNamespace(
        state=types.SimpleNamespace(session_id="probe-session-1", active_mode_name=""),
        decision=None,
        options=types.SimpleNamespace(profile=None),
        llm_adapter=types.SimpleNamespace(client=None),
        user_input="Complete the requested update.",
        _services=types.SimpleNamespace(runner=types.SimpleNamespace(skill_api=None)),
    )
    if with_field:
        ns.context_llm_call_id = None
    return ns


def check_c1():
    """bug_specific: the released source must carry the corrected fixture."""
    files = find_fixture_files()
    paths = shipped_paths()
    n_tests = sum(1 for s in paths if s.startswith("tests/") or "/tests/" in s)
    if not files:
        return False, (
            "released artifact openminion %s ships no %s (dist files=%d, tests/* files=%d); "
            "published source cannot evidence the #1056 fixture correction"
            % (dist().version, FIXTURE_REL, len(paths), n_tests)
        )
    path = files[0]
    block, has_test = fixture_block(path)
    has_field = bool(re.search(FIELD + r"\s*=\s*None", block)) or bool(re.search(FIELD + r"\s*=", block))
    return (has_field and has_test), (
        "fixture=%s declares %s=%s target_test_present=%s"
        % (path[-60:], FIELD, has_field, has_test)
    )


def check_c2():
    """Acceptance: production code unchanged by the fix (no defensive getattr)."""
    from openminion.modules.brain.loop.adaptive import context as adaptive_context
    src = inspect.getsource(adaptive_context._adaptive_loop_metadata)
    direct = ("ctx." + FIELD) in src
    defensive = ("getattr(ctx, \"" + FIELD + "\"") in src or ("getattr(ctx, '" + FIELD + "'") in src
    return (direct and not defensive), (
        "released _adaptive_loop_metadata keeps the direct ctx.%s read (direct=%s defensive_getattr=%s) "
        "-> production brain/core unchanged by #1056" % (FIELD, direct, defensive)
    )


def check_c3():
    """Acceptance: the field the fixture mirrors is declared by ExecutionContext."""
    from openminion.modules.brain.execution.loop_contracts import ExecutionContext
    default = "<absent>"
    ok = False
    if dataclasses.is_dataclass(ExecutionContext):
        flds = {f.name: f for f in dataclasses.fields(ExecutionContext)}
        f = flds.get(FIELD)
        if f is not None:
            default = repr(f.default)
            ok = f.default is None
    else:
        mf = getattr(ExecutionContext, "model_fields", None)
        if isinstance(mf, dict) and FIELD in mf:
            default = repr(mf[FIELD].get("default", None))
            ok = mf[FIELD].get("default", None) is None
        else:
            sig = inspect.signature(ExecutionContext.__init__)
            p = sig.parameters.get(FIELD)
            if p is not None:
                default = repr(p.default)
                ok = p.default is None
    return ok, "ExecutionContext.%s default=%s (field the corrected fixture mirrors)" % (FIELD, default)


def check_c4():
    """Acceptance: the corrected ctx fake flows through the released production path."""
    from openminion.modules.brain.loop.adaptive import context as adaptive_context
    meta = adaptive_context._adaptive_loop_metadata(ctx_fake(True), purpose="act")
    ok = isinstance(meta, dict)
    propagated = None
    try:
        probe = ctx_fake(True)
        probe.context_llm_call_id = "llm-call-abc"
        propagated = adaptive_context._adaptive_loop_metadata(probe, purpose="act").get(FIELD)
    except Exception as exc:  # noqa: BLE001
        propagated = "error:%s" % exc
    return ok, (
        "corrected ctx fake accepted by released _adaptive_loop_metadata -> %s, %s propagated=%s"
        % (type(meta).__name__, FIELD, propagated)
    )


def check_c5():
    """Defect mechanism: the stale fake still trips the original AttributeError."""
    from openminion.modules.brain.loop.adaptive import context as adaptive_context
    try:
        adaptive_context._adaptive_loop_metadata(ctx_fake(False), purpose="act")
    except AttributeError as exc:
        return (FIELD in str(exc)), "stale ctx fake reproduces the original defect: %s" % exc
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)
    return False, "stale ctx fake did NOT raise AttributeError (production read is defensive)"


def check_c6():
    """Acceptance: run the unchanged targeted readiness test from the released source."""
    files = find_fixture_files()
    missing = []
    if not files:
        missing.append("released source does not ship %s" % FIXTURE_REL)
    if importlib.util.find_spec("pytest") is None:
        missing.append("pytest is not installed in this release probe environment")
    if missing:
        return False, "cannot run %s: %s" % (TARGET_TEST, "; ".join(missing)), "env-missing"
    root = os.path.dirname(os.path.dirname(os.path.abspath(files[0])))
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", FIXTURE_REL + "::" + TARGET_TEST],
        cwd=root, capture_output=True, text=True, timeout=600,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    defect = "AttributeError" in out and FIELD in out
    return (proc.returncode == 0 and not defect), (
        "pytest rc=%s original_defect_in_output=%s tail=%s"
        % (proc.returncode, defect, out[-140:].replace("\n", " "))
    )


def check_c7():
    """Acceptance item 1: the installed artifact is the published release under test."""
    d = dist()
    wheel = d.read_text("WHEEL") or ""
    direct = d.read_text("direct_url.json") or ""
    paths = shipped_paths()
    tag = ""
    m = re.search(r"^Tag:\s*(.+)$", wheel, re.M)
    if m:
        tag = m.group(1).strip()
    n_tests = sum(1 for s in paths if s.startswith("tests/") or "/tests/" in s)
    ok = bool(d.version) and bool(tag) and bool(paths)
    return ok, (
        "installed published release openminion %s wheel_tag=%s direct_url=%s dist_files=%d tests_files=%d"
        % (d.version, tag, "yes" if direct else "no", len(paths), n_tests)
    )


run("c1",
    "The published release ships the self-improvement product-loop test source whose ctx fake declares the "
    "context_llm_call_id field added by PR #1056.",
    check_c1, bug_specific=True)
run("c2",
    "The released production _adaptive_loop_metadata still reads ctx.context_llm_call_id directly, i.e. #1056 "
    "changed no production brain/core code.",
    check_c2)
run("c3",
    "The released ExecutionContext declares context_llm_call_id with default None, the field the corrected "
    "fixture mirrors.",
    check_c3)
run("c4",
    "A ctx fake declaring context_llm_call_id (the fix's fixture shape) flows through the released "
    "_adaptive_loop_metadata without the original AttributeError.",
    check_c4)
run("c5",
    "A stale ctx fake without context_llm_call_id still reproduces the original defect "
    "AttributeError in the released production path, so the fixture correction is mandatory.",
    check_c5)
run("c6",
    "The unchanged targeted self-improvement readiness test can be executed from the released source with its "
    "dependencies.",
    check_c6)
run("c7",
    "The installed artifact is the published openminion release under test, with inspectable wheel metadata.",
    check_c7)
print("DONE", flush=True)
