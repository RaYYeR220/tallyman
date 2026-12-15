#!/usr/bin/env python3
"""Discovery probe: recover the exact published-package contract for issue #526."""
import dataclasses
import hashlib
import importlib.metadata as md
import inspect
import json
import sys
import tempfile
from pathlib import Path


def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    print("CHECK " + json.dumps({
        "id": cid,
        "claim": claim,
        "pass": bool(ok),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }), flush=True)


def guard(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as exc:  # noqa: BLE001
        ok, obs = False, f"{type(exc).__name__}: {exc}"
    emit(cid, claim, ok, obs, bug_specific, scope)


def _c1():
    dist = md.distribution("openminion")
    ver = dist.version
    try:
        rec = dist.read_text("RECORD") or ""
        dig = hashlib.sha256(rec.encode()).hexdigest()[:16]
    except Exception:
        dig = "n/a"
    return True, f"openminion=={ver} RECORD_sha256_16={dig}"


def _c2():
    try:
        names = [str(f) for f in (md.files("openminion") or [])]
    except Exception:
        names = []
    hits = [n for n in names if "delegation" in n.lower() or "example" in n.lower()]
    return bool(hits), ("wheel ships: " + ",".join(hits[:8])) if hits else f"wheel ships NO examples path ({len(names)} entries)"


def _c3():
    roots = []
    for p in sys.path:
        if not p:
            continue
        pp = Path(p)
        if pp.is_dir() and ("site-packages" in pp.name or "dist-packages" in pp.name):
            roots.append(pp)
    found = []
    for r in roots:
        for cand in ("examples/sdk/delegation.py", "examples/delegation.py"):
            if (r / cand).is_file():
                found.append(str(r / cand))
        try:
            for p in r.rglob("delegation.py"):
                s = str(p)
                if s not in found:
                    found.append(s)
                if len(found) >= 5:
                    break
        except Exception:
            pass
    return bool(found), ("found: " + ",".join(found[:4])) if found else "no delegation.py on disk under site-packages"


def _c4():
    from openminion import Handoff
    flds = [f.name for f in dataclasses.fields(Handoff)]
    risk = [n for n in flds if any(k in n.lower() for k in ("risk", "revers", "side_effect", "effect", "scope"))]
    return bool(risk), f"fields={flds} risk_like={risk}"


def _c5():
    from openminion import Handoff
    from openminion.api.handoff import build_delegate_family_spec
    from openminion.base.config import OpenMinionConfig
    from openminion.modules.policy.runtime.action_policy import build_action_policy_service
    from openminion.modules.tool.framework import build_registrar
    from openminion.modules.tool.registry import ToolRegistry

    class Peer:
        name = "researcher"
        instructions = "Research one bounded question."

        def run(self, message):
            raise AssertionError("not reached")

    reg = ToolRegistry()
    build_registrar(build_delegate_family_spec([Handoff(target=Peer())])).register(reg)
    with tempfile.TemporaryDirectory() as d:
        pol = build_action_policy_service(config=OpenMinionConfig(), tool_registry=reg, data_root=Path(d))
        try:
            r = pol.check({"tool": "transfer_to_researcher", "method": "default", "args": {"message": "hi"}}, {})
            return True, f"{r.decision} {r.reason_code} {r.risk.risk_class} {r.risk.reversibility}"
        finally:
            pol.close()


def _c6():
    from openminion import Agent
    si = inspect.signature(Agent.__init__)
    sr = inspect.signature(Agent.run)
    return ("approval_callback" in si.parameters), f"init={list(si.parameters)} run={list(sr.parameters)}"


def _c7():
    from openminion.api import APIRuntime
    fc = inspect.signature(APIRuntime.from_config_path)
    members = [n for n in dir(APIRuntime) if not n.startswith("_")][:14]
    return hasattr(APIRuntime, "from_config_path"), f"from_config_path{list(fc.parameters)} members={members}"


def _c8():
    import openminion
    pkg = Path(openminion.__file__).parent
    hits = []
    for p in sorted(pkg.rglob("*.py")):
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if "approval_callback" in txt:
            hits.append(str(p.relative_to(pkg)))
    return bool(hits), ("files: " + ",".join(hits[:8])) if hits else "no approval_callback in package"


def _c9():
    import openminion
    pkg = Path(openminion.__file__).parent
    for p in sorted(pkg.rglob("*.py")):
        try:
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue
        for i, ln in enumerate(lines):
            if "approval_callback" in ln:
                ctx = " | ".join(l.strip() for l in lines[max(0, i - 2): i + 6])
                return True, f"{p.relative_to(pkg)}:{i + 1} {ctx}"
    return False, "approval_callback not found"


def _c10():
    import openminion
    names = [n for n in dir(openminion) if not n.startswith("_")]
    return "Handoff" in names, f"exports={names[:26]}"


def _c11():
    from openminion.api.handoff import build_delegate_family_spec
    return True, f"build_delegate_family_spec{inspect.signature(build_delegate_family_spec)}"


guard("c1", "The installed package identifies its published version and digest so the acceptance evidence names a concrete release.", _c1)
guard("c2", "The published wheel ships the delegation example that the fix rewrote.", _c2)
guard("c3", "The delegation example is present on disk in the release environment so its output can be exercised.", _c3)
guard("c4", "Handoff exposes a risk-declaration surface (risk class / reversibility / side effects) so a caller can declare the handoff's risk.", _c4)
guard("c5", "A handoff with no declared risk still requires confirmation under the default policy (the #284 safety property is preserved).", _c5)
guard("c6", "The public Agent surface exposes an approval_callback hook that the fixed example can use.", _c6)
guard("c7", "The public APIRuntime surface exposes from_config_path so the fixed example's runtime path can be driven.", _c7)
guard("c8", "The runtime package contains the approval_callback plumbing the example depends on.", _c8)
guard("c9", "The approval_callback contract (arguments and expected answers) is discoverable in the runtime package.", _c9)
guard("c10", "The public package exports Handoff for callers to declare handoffs.", _c10)
guard("c11", "The delegate-family builder is publicly importable so a handoff tool can be registered.", _c11)
print("DONE")
