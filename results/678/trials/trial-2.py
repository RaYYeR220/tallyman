#!/usr/bin/env python3
"""Discovery + release-acceptance probe for openminion issue #678 (trial 2).

R_PREV = 0.1.20 (negative control) / R_FIX = 0.1.21 (first release with the fix).
"""
from __future__ import annotations

import dataclasses
import importlib
import inspect
import json
import pathlib

APPROVAL_PKG = "openminion.modules.brain.runtime.approval"

_ctx = None
_ctx_err = None
_res_cache = None
_reg_cache = None


def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    print("CHECK " + json.dumps({
        "id": cid, "claim": claim, "pass": bool(ok), "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific), "scope": scope,
    }, ensure_ascii=False), flush=True)


def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as exc:
        ok, obs = False, f"{type(exc).__name__}: {exc}"
    emit(cid, claim, ok, obs, bug_specific, scope)


def need():
    global _ctx, _ctx_err
    if _ctx is None and _ctx_err is None:
        try:
            pkg = importlib.import_module(APPROVAL_PKG)
            mods = {n: importlib.import_module(APPROVAL_PKG + "." + n)
                    for n in ("gate", "protocol", "registry", "llm")}
            _ctx = {"pkg": pkg}
            _ctx.update(mods)
        except Exception as exc:
            _ctx_err = exc
    if _ctx is None:
        raise RuntimeError(f"approval package not importable: {_ctx_err}")
    return _ctx


def pkg_dir():
    return pathlib.Path(need()["pkg"].__file__).parent


def extract_pairs(obj):
    """Recursively pull (tool_id, action) pairs out of a criteria document."""
    pairs = []
    seen = set()

    def add(a, b):
        key = (str(a), str(b))
        if key not in seen:
            seen.add(key)
            pairs.append(key)

    def walk(o, path):
        if isinstance(o, dict):
            tid = o.get("tool_id") or o.get("tool") or o.get("tool_family")
            act = o.get("action") or o.get("action_name") or o.get("action_id")
            txt = o.get("criteria_text") or o.get("criteria") or o.get("text") or o.get("description")
            if tid and act:
                add(tid, act)
                return
            if txt and len(path) >= 2:
                add(path[-2], path[-1])
                return
            for k, v in o.items():
                walk(v, path + [str(k)])
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, path + [str(i)])

    walk(obj, [])
    return pairs


def shipped_resources():
    """Every non-python resource shipped inside the approval package."""
    global _res_cache
    if _res_cache is not None:
        return _res_cache
    root = pkg_dir()
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix not in (".py", ".pyc"):
            files.append(p)
    _res_cache = files
    return files


def resource_pairs():
    pairs, per_file = [], {}
    for p in shipped_resources():
        try:
            if p.suffix == ".json":
                data = json.loads(p.read_text(encoding="utf-8"))
                ps = extract_pairs(data)
            else:
                ps = []
        except Exception:
            ps = []
        per_file[p.name] = len(ps)
        for t in ps:
            if t not in pairs:
                pairs.append(t)
    return pairs, per_file


def registry_pairs():
    """(pairs, error) from the default criteria registry."""
    global _reg_cache
    if _reg_cache is not None:
        return _reg_cache
    c = need()
    reg = c["registry"].default_criteria_registry()
    found = {}

    def pair_of(obj):
        tid = getattr(obj, "tool_id", None)
        act = getattr(obj, "action", None)
        if tid is None and isinstance(obj, dict):
            tid = obj.get("tool_id") or obj.get("tool")
            act = obj.get("action")
        if tid is None or act is None:
            return None
        return (str(tid), str(act))

    def walk(obj, depth=0):
        if depth > 8:
            return
        p = pair_of(obj)
        if p is not None:
            found.setdefault(p, obj)
            return
        if isinstance(obj, dict):
            for v in obj.values():
                walk(v, depth + 1)
        elif isinstance(obj, (list, tuple, set, frozenset)):
            for v in obj:
                walk(v, depth + 1)

    for name in ("list_criteria", "all_criteria", "criteria", "entries", "all",
                 "get_all", "iter_criteria", "criterias", "as_dict", "to_dict", "items"):
        attr = getattr(reg, name, None)
        if callable(attr):
            try:
                walk(attr())
            except Exception:
                pass
    try:
        for v in vars(reg).values():
            walk(v)
    except Exception:
        pass
    _reg_cache = (sorted(found), found)
    return _reg_cache


class StubVerifier:
    def __init__(self, decision="approve", rationale="stub_verifier_ok"):
        self.decision = decision
        self.rationale = rationale
        self.calls = []

    def verify(self, *args, **kwargs):
        self.calls.append(kwargs.get("action"))
        V = need()["protocol"].ApprovalVerdict
        return V(decision=self.decision, rationale=self.rationale)


def all_pairs():
    rp, _ = resource_pairs()
    try:
        gp, _ = registry_pairs()
    except Exception:
        gp = []
    merged = []
    for p in list(gp) + list(rp):
        if p not in merged:
            merged.append(p)
    return merged


def run_matrix(pairs):
    c = need()
    gate = c["gate"].gate_destructive_action
    cfg = c["gate"].ActionApprovalConfig
    rows = []
    for (tool_id, action) in pairs:
        for enabled in (False, True):
            stub = StubVerifier()
            rec = {"tool": tool_id, "action": action, "enabled": enabled, "calls": len(stub.calls)}
            try:
                v = gate(tool_id=tool_id, action=action,
                         action_args={"path": "/tmp/probe-target", "target": "probe-target"},
                         state={"phase": "probe"}, verifier=stub,
                         config=cfg(enabled=enabled, model_name="probe-model"))
                rec.update({"calls": len(stub.calls), "decision": getattr(v, "decision", None),
                            "rationale": getattr(v, "rationale", None),
                            "model": getattr(v, "model", None), "error": None})
            except Exception as exc:
                rec.update({"decision": None, "rationale": None, "model": None,
                            "error": f"{type(exc).__name__}: {exc}"})
            rows.append(rec)
    return rows


def c_release():
    try:
        from importlib.metadata import version
        return True, f"openminion=={version('openminion')}"
    except Exception as exc:
        return False, f"version unavailable: {exc}"


def c_surface():
    c = need()
    names = ["ActionApprovalConfig", "ActionApprovalVerifier", "ApprovalCriteria",
             "ApprovalCriteriaRegistry", "ApprovalVerdict", "LLMActionApprovalVerifier",
             "default_criteria_registry", "gate_destructive_action"]
    missing = [n for n in names if not hasattr(c["pkg"], n)]
    return (not missing), f"exports_ok={len(names)-len(missing)}/{len(names)} missing={missing}"


def c_ownership_doc():
    doc = (need()["pkg"].__doc__ or "").lower()
    ok = "policy" in doc and ("no in-tree production caller" in doc or "retained import surface" in doc)
    return ok, f"policy_owner={'policy' in doc} retained_surface={'retained import surface' in doc}"


def c_res_files():
    files = shipped_resources()
    names = [p.name for p in files]
    return bool(files), f"shipped_resources={names}"


def c_res_raw():
    files = shipped_resources()
    if not files:
        return False, "no non-python resources shipped in the approval package"
    txt = files[0].read_text(encoding="utf-8", errors="ignore")
    return True, f"first_resource={files[0].name} raw={txt[:220]}"


def c_res_pairs():
    pairs, per_file = resource_pairs()
    return bool(pairs), f"resource_pairs={len(pairs)} per_file={per_file} sample={pairs[:6]}"


def c_registry_load():
    try:
        gp, _ = registry_pairs()
        return bool(gp), f"registry_loaded_pairs={len(gp)} sample={gp[:6]}"
    except Exception as exc:
        return False, f"default_criteria_registry raised {type(exc).__name__}: {exc}"


def c_registry_api():
    c = need()
    reg = c["registry"].default_criteria_registry()
    names = [n for n in dir(reg) if not n.startswith("_")]
    return bool(names), f"registry_public={names[:12]}"


def c_matrix():
    pairs = all_pairs()
    rows = run_matrix(pairs)
    errs = [r for r in rows if r["error"]]
    return (len(rows) == 16 and not errs), \
        f"pairs={len(pairs)} controls={len(rows)} errors={len(errs)} first={rows[0] if rows else None}"


def c_disabled():
    rows = [r for r in run_matrix(all_pairs()) if not r["enabled"]]
    if not rows:
        return False, "no disabled controls"
    ok = all(r["calls"] == 0 for r in rows)
    return ok, f"disabled={len(rows)} calls={sorted({r['calls'] for r in rows})} dec={sorted({str(r['decision']) for r in rows})}"


def c_enabled():
    rows = [r for r in run_matrix(all_pairs()) if r["enabled"]]
    if not rows:
        return False, "no enabled controls"
    ok = all(r["calls"] == 1 for r in rows)
    return ok, f"enabled={len(rows)} calls={sorted({r['calls'] for r in rows})} dec={sorted({str(r['decision']) for r in rows})}"


def c_model():
    rows = [r for r in run_matrix(all_pairs()) if r["enabled"]]
    if not rows:
        return False, "no enabled controls"
    ok = all(str(r["model"]) == "probe-model" for r in rows)
    default_model = need()["gate"].ActionApprovalConfig().model_name
    return ok, f"verdict_models={sorted({str(r['model']) for r in rows})} config_default={default_model}"


def c_llm_api():
    cls = need()["llm"].LLMActionApprovalVerifier
    flds = [(f.name, f.default) for f in dataclasses.fields(cls)] if dataclasses.is_dataclass(cls) else []
    return True, f"fields={flds} sig={str(inspect.signature(cls))[:120]}"


def c_policy_owner():
    try:
        pol = importlib.import_module("openminion.modules.policy")
    except Exception as exc:
        return False, f"modules.policy not importable: {exc}"
    names = [n for n in dir(pol) if "confirm" in n.lower() or "grant" in n.lower()]
    return bool(names), f"policy_names={names[:8]}"


check("c_release", "The probe runs against a published openminion release.", c_release)
check("c_surface", "The installed package exposes the retained approval import surface.", c_surface)
check("c_ownership_doc", "The approval package documents that policy confirmation owns destructive-action approval.", c_ownership_doc)
check("c_res_files", "The installed approval package ships its criteria resources.", c_res_files, bug_specific=True)
check("c_res_raw", "A shipped criteria resource is present and readable.", c_res_raw, bug_specific=True)
check("c_res_pairs", "The shipped criteria resources define the destructive-action criteria pairs.", c_res_pairs, bug_specific=True)
check("c_registry_load", "The default criteria registry loads from a clean installed package.", c_registry_load, bug_specific=True)
check("c_registry_api", "The default criteria registry exposes an inspectable API.", c_registry_api)
check("c_matrix", "The complete enabled/disabled approval control matrix of 16 controls runs without error.", c_matrix, bug_specific=True)
check("c_disabled", "Disabled approval controls never consult the verifier.", c_disabled)
check("c_enabled", "Enabled approval controls consult the verifier exactly once.", c_enabled)
check("c_model", "The judge model is the configured one, not a hardcoded vendor id.", c_model)
check("c_llm_api", "The installed LLM approval verifier exposes an inspectable constructor.", c_llm_api)
check("c_policy_owner", "The policy module exposes the confirmation flow that owns destructive-action approval.", c_policy_owner)
print("DONE", flush=True)
