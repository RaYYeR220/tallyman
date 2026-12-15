#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #678.

R_PREV = 0.1.20 (negative control) / R_FIX = 0.1.21 (first release containing the fix).
Verifies, from the installed published package only:
  * the retained approval import surface is importable,
  * the documented ownership boundary for destructive-action approval,
  * the default criteria registry is populated in a clean site-packages install,
  * the complete enabled/disabled approval control matrix (16 controls),
  * disabled controls never consult the verifier, enabled controls consult it
    and pass the verdict decision through,
  * the judge model used is the configured one, not a hardcoded vendor id.
"""
from __future__ import annotations

import dataclasses
import hashlib
import importlib
import inspect
import json
import pathlib

APPROVAL_PKG = "openminion.modules.brain.runtime.approval"
PROBE_MODEL = "probe-model"

_ctx = None
_ctx_err = None
_entries_cache = None
_rows_cache = None


def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    payload = {
        "id": cid,
        "claim": claim,
        "pass": bool(ok),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(payload, ensure_ascii=False), flush=True)


def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as exc:  # never abort the whole probe
        ok, obs = False, f"{type(exc).__name__}: {exc}"
    emit(cid, claim, ok, obs, bug_specific, scope)


def ctx():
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
    return _ctx


def need():
    c = ctx()
    if c is None:
        raise RuntimeError(f"approval package not importable: {_ctx_err}")
    return c


def _pair(obj):
    tid = getattr(obj, "tool_id", None)
    act = getattr(obj, "action", None)
    if tid is None and isinstance(obj, dict):
        tid = obj.get("tool_id")
        act = obj.get("action")
    if tid is None or act is None:
        return None
    return (str(tid), str(act))


def criteria_entries():
    """Enumerate every (tool_id, action) criteria the default registry holds."""
    global _entries_cache
    if _entries_cache is not None:
        return _entries_cache
    c = need()
    reg = c["registry"].default_criteria_registry()
    found = {}

    def walk(obj, depth=0):
        if depth > 6:
            return
        p = _pair(obj)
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
    _entries_cache = found
    return found


class StubVerifier:
    """Stub implementation of the ActionApprovalVerifier protocol."""

    def __init__(self, decision="approve", rationale="stub_verifier_ok"):
        self.decision = decision
        self.rationale = rationale
        self.calls = []

    def verify(self, *args, **kwargs):
        self.calls.append({
            "action": kwargs.get("action", args[0] if len(args) > 0 else None),
            "state": kwargs.get("state", args[1] if len(args) > 1 else None),
            "criteria": kwargs.get("criteria", args[2] if len(args) > 2 else None),
        })
        verdict_cls = need()["protocol"].ApprovalVerdict
        return verdict_cls(decision=self.decision, rationale=self.rationale)


def run_matrix():
    """Run every (criteria x enabled/disabled) control through the gate."""
    global _rows_cache
    if _rows_cache is not None:
        return _rows_cache
    c = need()
    gate = c["gate"].gate_destructive_action
    cfg_cls = c["gate"].ActionApprovalConfig
    rows = []
    for (tool_id, action) in sorted(criteria_entries()):
        for enabled in (False, True):
            stub = StubVerifier()
            rec = {"tool": tool_id, "action": action, "enabled": enabled}
            try:
                v = gate(tool_id=tool_id, action=action,
                         action_args={"path": "/tmp/probe-target", "target": "probe-target"},
                         state={"phase": "probe"}, verifier=stub,
                         config=cfg_cls(enabled=enabled, model_name=PROBE_MODEL))
                rec.update({"calls": len(stub.calls),
                            "decision": getattr(v, "decision", None),
                            "rationale": getattr(v, "rationale", None),
                            "model": getattr(v, "model", None),
                            "error": None})
            except Exception as exc:
                rec.update({"calls": len(stub.calls), "decision": None, "rationale": None,
                            "model": None, "error": f"{type(exc).__name__}: {exc}"})
            rows.append(rec)
    _rows_cache = rows
    return rows


def rows():
    return run_matrix()


def c_release():
    try:
        import openminion
        ver = getattr(openminion, "__version__", None)
        if ver is None:
            from importlib.metadata import version
            ver = version("openminion")
        return True, f"openminion=={ver}"
    except Exception as exc:
        return False, f"version unavailable: {exc}"


def c_surface():
    c = need()
    names = ["ActionApprovalConfig", "ActionApprovalVerifier", "ApprovalCriteria",
             "ApprovalCriteriaRegistry", "ApprovalVerdict", "LLMActionApprovalVerifier",
             "default_criteria_registry", "gate_destructive_action"]
    missing = [n for n in names if not hasattr(c["pkg"], n)]
    if missing:
        return False, f"missing exports: {missing}"
    return True, f"all {len(names)} approval exports importable from {APPROVAL_PKG}"


def c_ownership_doc():
    c = need()
    doc = (c["pkg"].__doc__ or "")
    low = doc.lower()
    ok = ("policy" in low) and ("no in-tree production caller" in low
                                or "retained import surface" in low)
    return ok, (f"doc_len={len(doc)} mentions_policy_owner={'policy' in low} "
                f"retained_surface={'retained import surface' in low}")


def c_registry():
    entries = criteria_entries()
    with_text = 0
    for obj in entries.values():
        txt = getattr(obj, "criteria_text", None)
        if txt is None and isinstance(obj, dict):
            txt = obj.get("criteria_text")
        if txt:
            with_text += 1
    ok = len(entries) > 0 and with_text == len(entries)
    return ok, f"criteria_pairs={len(entries)} with_criteria_text={with_text} sample={sorted(entries)[:3]}"


def c_matrix_16():
    entries = criteria_entries()
    rs = rows()
    errs = [r for r in rs if r["error"]]
    ok = len(rs) == 16 and not errs
    return ok, (f"controls={len(rs)} pairs={len(entries)} x2 errors={len(errs)} "
                f"first={rs[0]['tool'] if rs else None}/{rs[0]['action'] if rs else None}")


def c_disabled_bypass():
    dis = [r for r in rows() if not r["enabled"]]
    if not dis:
        return False, "no disabled controls ran"
    ok = all(r["calls"] == 0 for r in dis)
    return ok, (f"disabled_controls={len(dis)} verifier_calls={sorted({r['calls'] for r in dis})} "
                f"decisions={sorted({str(r['decision']) for r in dis})}")


def c_enabled_calls_verifier():
    en = [r for r in rows() if r["enabled"]]
    if not en:
        return False, "no enabled controls ran"
    ok = all(r["calls"] == 1 for r in en)
    return ok, (f"enabled_controls={len(en)} verifier_calls={sorted({r['calls'] for r in en})} "
                f"decisions={sorted({str(r['decision']) for r in en})}")


def c_decision_passthrough():
    en = [r for r in rows() if r["enabled"]]
    if not en:
        return False, "no enabled controls ran"
    mism = [r for r in en if r["decision"] != "approve"]
    rej = None
    try:
        c = need()
        first = sorted(criteria_entries())[0]
        stub = StubVerifier(decision="reject", rationale="stub_reject")
        v = c["gate"].gate_destructive_action(
            tool_id=first[0], action=first[1], action_args={"path": "/tmp/probe-target"},
            state={"phase": "probe"}, verifier=stub,
            config=c["gate"].ActionApprovalConfig(enabled=True, model_name=PROBE_MODEL))
        rej = getattr(v, "decision", None)
    except Exception as exc:
        rej = f"error:{type(exc).__name__}"
    ok = (not mism) and rej == "reject"
    return ok, (f"enabled_non_approve={[(r['tool'], str(r['decision'])) for r in mism][:3]} "
                f"reject_passthrough={rej}")


def c_configured_model():
    c = need()
    en = [r for r in rows() if r["enabled"]]
    if not en:
        return False, "no enabled controls ran"
    models = sorted({str(r["model"]) for r in en})
    default_model = c["gate"].ActionApprovalConfig().model_name
    ok = all(str(r["model"]) == PROBE_MODEL for r in en)
    return ok, f"verdict_models={models} config_default_model={default_model}"


def c_llm_verifier_api():
    c = need()
    cls = c["llm"].LLMActionApprovalVerifier
    flds = ([(f.name, f.default) for f in dataclasses.fields(cls)]
            if dataclasses.is_dataclass(cls) else [])
    sig = str(inspect.signature(cls))
    ok = bool(sig)
    return ok, f"fields={flds} sig={sig[:150]}"


def c_files_inventory():
    c = need()
    root = pathlib.Path(c["pkg"].__file__).parent
    files = sorted(p for p in root.rglob("*") if p.is_file())
    names = [str(p.relative_to(root)).replace("\\", "/") for p in files]
    h = hashlib.sha256()
    for p in files:
        h.update(p.read_bytes())
    return True, f"approval_files={len(names)} names={names[:7]} tree_sha256={h.hexdigest()[:16]}"


def c_criteria_assets():
    c = need()
    root = pathlib.Path(c["pkg"].__file__).parent
    assets = [str(p.relative_to(root)).replace("\\", "/") for p in sorted(root.rglob("*"))
              if p.is_file() and p.suffix not in (".py", ".pyc")]
    subdirs = sorted(p.name for p in root.iterdir() if p.is_dir())
    ok = bool(assets) or "criteria" in subdirs
    return ok, f"non_py_assets={assets[:5]} subdirs={subdirs}"


def c_policy_owner():
    try:
        pol = importlib.import_module("openminion.modules.policy")
    except Exception as exc:
        return False, f"modules.policy not importable: {exc}"
    names = [n for n in dir(pol) if "confirm" in n.lower() or "grant" in n.lower()]
    return bool(names), f"policy_confirmation_names={names[:6]}"


def c_artifact_digests():
    return False, ("installed package only: the retained wheel/sdist archives and the "
                   "merge 060ec95d expected digests are not available here; installed "
                   "tree digest recorded in c_files_inventory")


check("c_release", "The probe runs against a published openminion release.", c_release)
check("c_surface", "The installed package exposes the retained approval import surface.", c_surface)
check("c_ownership_doc", "The approval package documents that policy confirmation owns destructive-action approval.", c_ownership_doc)
check("c_registry", "The default approval criteria registry is populated in a clean installed package.", c_registry, bug_specific=True)
check("c_matrix_16", "The complete enabled/disabled approval control matrix of 16 controls runs without error.", c_matrix_16, bug_specific=True)
check("c_disabled_bypass", "Disabled approval controls never consult the verifier.", c_disabled_bypass)
check("c_enabled_calls_verifier", "Enabled approval controls consult the verifier exactly once.", c_enabled_calls_verifier)
check("c_decision_passthrough", "Enabled controls pass the verifier decision through (approve and reject).", c_decision_passthrough)
check("c_configured_model", "The judge model is the configured one, not a hardcoded vendor id.", c_configured_model)
check("c_llm_verifier_api", "The installed LLM approval verifier exposes an inspectable constructor.", c_llm_verifier_api)
check("c_files_inventory", "The installed approval package resource inventory is recordable for digest comparison.", c_files_inventory)
check("c_criteria_assets", "The installed approval package ships its criteria definitions.", c_criteria_assets, bug_specific=True)
check("c_policy_owner", "The policy module exposes the confirmation flow that owns destructive-action approval.", c_policy_owner)
check("c_artifact_digests", "The four changed resources' wheel/sdist byte digests match merge 060ec95d.", c_artifact_digests, scope="env-missing")
print("DONE", flush=True)
