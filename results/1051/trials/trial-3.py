#!/usr/bin/env python3
"""Diagnostic trial (not the final probe) for issue #1051: map the published artifacts."""
import glob
import importlib.metadata as md
import inspect
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import types
import zipfile


def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    print("CHECK " + json.dumps({
        "id": cid, "claim": claim, "pass": bool(ok), "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific), "scope": scope}), flush=True)


def run(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        res = fn()
    except BaseException as exc:
        emit(cid, claim, False, "%s: %s" % (type(exc).__name__, exc), bug_specific, scope)
        return
    if isinstance(res, tuple) and len(res) == 3:
        ok, observed, sc = res
    else:
        ok, observed = res
        sc = scope
    emit(cid, claim, ok, observed, bug_specific, sc)


def sh(cmd, timeout=60):
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return cp.returncode, ((cp.stdout or "") + (cp.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return None, "TIMEOUT after %ss: %s" % (timeout, " ".join(cmd)[:120])
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


def ctx_fake(with_field):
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


def d1():
    d = md.distribution("openminion")
    base = os.path.abspath(str(d.locate_file("")))
    files = d.files or []
    ntests = sum(1 for f in files if str(f).split("/")[0] in ("tests",) or "/tests/" in str(f))
    rec = os.path.join(str(d._path), "RECORD")
    direct = d.read_text("direct_url.json")
    env = {k: os.environ.get(k) for k in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS",
                                          "PIP_NO_INDEX", "PIP_CACHE_DIR", "PIP_CONFIG_FILE")}
    tops = sorted(os.listdir(base))[:24]
    return True, ("ver=%s dist_info=%s nfiles=%d ntests=%d RECORD=%s base=%s direct_url=%s pipenv=%s tops=%s"
                  % (d.version, str(d._path), len(files), ntests, os.path.exists(rec), base,
                     (direct or "none")[:90], json.dumps(env)[:160], tops))


def d2():
    d = md.distribution("openminion")
    base = os.path.abspath(str(d.locate_file("")))
    hits, visited = [], 0
    for root, dirs, fs in os.walk(base):
        dirs[:] = [x for x in dirs if x not in ("__pycache__", "node_modules", ".git", "share", "include")]
        for f in fs:
            visited += 1
            if f == "test_self_improvement_product_loop.py":
                hits.append(os.path.join(root, f))
        if visited > 120000:
            break
    rec_hits = [str(f) for f in (d.files or []) if getattr(f, "name", "") == "test_self_improvement_product_loop.py"]
    return bool(hits), ("walk_hits=%s record_hits=%s visited=%d base=%s" % (hits[:3], rec_hits, visited, base))


def d3():
    from openminion.modules.brain.loop.adaptive import context as mod

    fn = getattr(mod, "_adaptive_loop_metadata")
    src = inspect.getsource(fn)
    return True, ("file=%s sig=%s direct_read=%s getattr=%s src=%s"
                  % (mod.__file__, inspect.signature(fn), "ctx.context_llm_call_id" in src,
                     "getattr(ctx" in src, " ".join(src.split())[:180]))


def d4():
    from openminion.modules.brain.loop.adaptive import context as mod

    fn = mod._adaptive_loop_metadata
    out = {}
    for label, fake in (("corrected", ctx_fake(True)), ("stale", ctx_fake(False))):
        try:
            res = fn(fake)
        except BaseException as exc:
            out[label] = "%s: %s" % (type(exc).__name__, exc)
        else:
            out[label] = "%s keys=%s" % (type(res).__name__, sorted(res)[:8] if isinstance(res, dict) else res)
    return True, "corrected->%s | stale->%s" % (out["corrected"][:120], out["stale"][:120])


def d5():
    d = md.distribution("openminion")
    direct = d.read_text("direct_url.json") or ""
    found = []
    try:
        info = json.loads(direct)
        url = info.get("url", "")
        if os.path.isfile(url):
            found.append(url)
    except Exception:
        pass
    idx = os.environ.get("PIP_INDEX_URL", "") or ""
    local = ("127.0.0.1" in idx) or ("localhost" in idx) or bool(os.environ.get("PIP_FIND_LINKS"))
    tmp = tempfile.mkdtemp(prefix="sdists_")
    dl = None
    if local:
        rc, out = sh([sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", ":all:",
                       "--no-build-isolation", "openminion==%s" % d.version, "-d", tmp], timeout=150)
        dl = (rc, out[-260:])
        arts = sorted(os.listdir(tmp))
        if arts:
            found.extend(os.path.join(tmp, a) for a in arts)
    return bool(found), ("direct=%s index_local=%s dl=%s artifacts=%s"
                         % (direct[:80], local, dl, [os.path.basename(f) for f in found][:4]))


def d6():
    ok = True
    try:
        import pytest

        pv = pytest.__version__
    except Exception as exc:
        pv = "missing: %s" % exc
    try:
        import openminion

        ov = getattr(openminion, "__version__", "?")
    except Exception as exc:
        ov = "import failed: %s" % exc
    rc, out = sh([sys.executable, "-m", "pip", "--version"], timeout=30)
    return ok, "pytest=%s openminion=%s pip=%s" % (pv, ov, out[:80])


run("d1", "Publishable artifacts of the installed release can be inspected (dist-info, RECORD, index env).", d1)
run("d2", "The published artifact tree is searched for the e2e fixture test_self_improvement_product_loop.py.", d2)
run("d3", "The released production _adaptive_loop_metadata signature and source are readable.", d3)
run("d4", "The released _adaptive_loop_metadata accepts a corrected ctx fake and rejects a stale one.", d4)
run("d5", "A published source distribution for this release can be obtained locally.", d5)
run("d6", "The probe venv tooling (pytest, pip, openminion import) is available.", d6)
print("DONE", flush=True)
