#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #478.

Freshness/grounding guard: openminion.modules.brain.runtime.verification.policy
-> verify_freshness_answer must require real live evidence for the news/finance/
regulation/shopping/sports freshness domains. Before the fix a live-data-sensitive
news answer backed only by a stale memory_ref passed the require_live_data
obligation, because _has_freshness_domain_evidence() returned True whenever the
domain string matched no canonical tool id (only 'weather' did).

Pure policy logic: no model, no network, no credentials, no git checkout.
"""
from __future__ import annotations

import enum
import hashlib
import importlib
import importlib.metadata as importlib_metadata
import inspect
import json
import os
import re
import sys
import typing

import openminion

POLICY = None
FRESH = None
ACTION_RESULT = None


def emit(cid, claim, passed, observed, bug_specific=False, scope="here"):
    payload = {
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    sys.stdout.write("CHECK " + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def run_check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        passed, observed = fn()
    except Exception as exc:  # noqa: BLE001
        passed, observed = False, "EXCEPTION %s: %s" % (type(exc).__name__, exc)
    emit(cid, claim, passed, observed, bug_specific, scope)


# --------------------------------------------------------------- API loading


def _default_for(annotation):
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _default_for(args[0]) if args else None
    if origin in (list, set, tuple, frozenset):
        return []
    if origin is dict:
        return {}
    if isinstance(annotation, type):
        if issubclass(annotation, enum.Enum):
            members = list(annotation)
            return members[0] if members else None
        if issubclass(annotation, bool):
            return False
        if issubclass(annotation, int):
            return 0
        if issubclass(annotation, float):
            return 0.0
        if issubclass(annotation, str):
            return "probe"
        if hasattr(annotation, "model_fields"):
            try:
                return annotation()
            except Exception:
                try:
                    return annotation.model_construct()
                except Exception:
                    return None
    return None


def load_api():
    global POLICY, FRESH, ACTION_RESULT
    POLICY = importlib.import_module("openminion.modules.brain.runtime.verification.policy")
    FRESH = importlib.import_module("openminion.modules.brain.schemas.freshness")
    ACTION_RESULT = getattr(POLICY, "ActionResult", None)
    if ACTION_RESULT is None:
        import pkgutil

        for mi in pkgutil.walk_packages(openminion.__path__, prefix="openminion."):
            try:
                mod = importlib.import_module(mi.name)
            except Exception:
                continue
            cand = getattr(mod, "ActionResult", None)
            if cand is None or getattr(cand, "__module__", "") != mi.name:
                continue
            fields = set(getattr(cand, "model_fields", {}) or {})
            if "status" in fields and "memory_refs" in fields:
                ACTION_RESULT = cand
                break


def make_action_result(**kwargs):
    fields = getattr(ACTION_RESULT, "model_fields", {}) or {}
    data = {}
    for name, field in fields.items():
        if name in kwargs:
            continue
        if getattr(field, "is_required", None) and field.is_required():
            data[name] = _default_for(field.annotation)
    data.setdefault("command_id", "probe-command-id")
    data.update(kwargs)
    return ACTION_RESULT(**data)


# --------------------------------------------------------------- helpers


def reasons_for(domain, tool_results=None, memory_refs=None):
    """Call the public freshness verifier exactly like the issue reproduction does."""
    contract = FRESH.FreshnessContract(domain=domain, time_sensitive=True, needs_live_data=True)
    obligations = FRESH.FreshnessObligations(require_live_data=True)
    kwargs = {}
    if tool_results is not None:
        kwargs["outputs"] = {"tool_results": tool_results}
    if memory_refs is not None:
        kwargs["memory_refs"] = memory_refs
    action_result = make_action_result(status="success", **kwargs)
    return POLICY.verify_freshness_answer(
        contract=contract,
        obligations=obligations,
        answer="candidate answer text",
        action_result=action_result,
    )


def tool(name, status="success", **extra):
    item = {"tool_name": name, "status": status}
    item.update(extra)
    return item


def memory_only(domain):
    return reasons_for(domain, memory_refs=["stale-memory-rec-1"])


def short(reasons):
    if not reasons:
        return "reasons=0 accepted"
    return "reasons=1 '%s'" % str(reasons[0])[:46]


# --------------------------------------------------------------- checks


def c_news_defect():
    reasons = memory_only("news")
    low = " | ".join(reasons).lower()
    ok = bool(reasons) and "news" in low and "live-data" in low
    return ok, short(reasons)


def c_other_domains():
    domains = ("finance", "regulation", "shopping", "sports", "general", "other")
    accepted = [d for d in domains if not memory_only(d)]
    return (not accepted), "rejected=%d/6 accepted=%s" % (
        len(domains) - len(accepted),
        ",".join(accepted) if accepted else "-",
    )


def c_domain_tool_binding():
    """Source-level: does the published policy bind freshness domains to live tool ids?"""
    src = inspect.getsource(POLICY)
    candidates = []
    for name in dir(POLICY):
        obj = getattr(POLICY, name, None)
        if isinstance(obj, dict) and obj:
            for key, value in obj.items():
                if str(key).lower().split(".")[-1] == "news":
                    candidates.append((name, str(value)))
        if callable(obj) and re.search(r"domain.*tool|tool.*domain", name, re.I):
            try:
                out = obj("news")
            except Exception:
                continue
            candidates.append((name, str(out)[:80]))
    for match in re.finditer(r"""['\"]news['\"]\s*:\s*([^\n]+)""", src):
        candidates.append(("<literal>", match.group(1).strip()[:80]))
    web = [c for c in candidates if re.search(r"web|search", c[1], re.I)]
    if web:
        return True, "binding=%s:%s" % (web[0][0], web[0][1][:52])
    return False, "no news->web/live-tool binding in the installed policy module"


def c_reason_wording():
    reasons = memory_only("news")
    text = " | ".join(reasons)
    low = text.lower()
    invented = [w for w in ("policy", "denied", "denial", "security", "budget",
                             "approval", "quota", "blocked") if w in low]
    ok = bool(reasons) and "news" in low and "live-data" in low and not invented
    return ok, "'%s' invented=%s" % (text[:48], invented or "none")


def c_version_binding():
    try:
        dist = importlib_metadata.version("openminion")
    except Exception as exc:  # noqa: BLE001
        return False, "metadata error %s" % exc
    path = os.path.abspath(POLICY.__file__)
    with open(path, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()[:10]
    ok = dist == getattr(openminion, "__version__", dist) and os.path.isfile(path)
    return ok, "openminion=%s policy_sha=%s" % (dist, sha)


def c_positive_control():
    reasons = reasons_for("news", tool_results=[tool("web.search")])
    return (not reasons), ("reasons=0 live evidence accepted" if not reasons else short(reasons))


def c_weather_domain():
    with_tool = reasons_for("weather", tool_results=[tool("weather")])
    mem_only = memory_only("weather")
    ok = (not with_tool) and bool(mem_only)
    return ok, "weather_tool_accepted=%s memory_only_rejected=%s" % (not with_tool, bool(mem_only))


def c_generic_missing_evidence():
    reasons = reasons_for("news")
    text = " | ".join(reasons)
    low = text.lower()
    ok = bool(reasons) and "live-data" in low and "domain" not in low
    return ok, ("'%s'" % text[:48]) if reasons else "reasons=0"


def c_failed_results():
    samples = [
        tool("web.search", "error"),
        tool("web.search", "failed"),
        tool("web.search", "blocked"),
        tool("web.search", "error", ok=False),
    ]
    accepted = [s["status"] for s in samples if not reasons_for("news", tool_results=[s])]
    return (not accepted), "rejected=%d/4 accepted=%s" % (
        4 - len(accepted), ",".join(accepted) if accepted else "-")


def c_ordinary_failures():
    statuses = ("timeout", "not_found", "rate_limited", "upstream_error", "exec_failed")
    accepted = [s for s in statuses if not reasons_for("news", tool_results=[tool("web.search", s)])]
    return (not accepted), "rejected=%d/5 accepted=%s" % (
        len(statuses) - len(accepted), ",".join(accepted) if accepted else "-")


def c_denial_forms():
    statuses = ("approval_required", "approval_denied", "policy_denied", "budget_denied")
    accepted = [s for s in statuses if not reasons_for("news", tool_results=[tool("web.search", s)])]
    return (not accepted), "rejected=%d/4 accepted=%s" % (
        len(statuses) - len(accepted), ",".join(accepted) if accepted else "-")


def c_batches():
    only_file = reasons_for("news", tool_results=[tool("file.read")])
    mixed_ok = reasons_for("news", tool_results=[tool("web.search", "error"), tool("web.search")])
    mixed_bad = reasons_for("news", tool_results=[tool("web.search", "error"), tool("file.read")])
    ok = bool(only_file) and (not mixed_ok) and bool(mixed_bad)
    return ok, "file_only_rejected=%s mixed_with_live_accepted=%s mixed_no_live_rejected=%s" % (
        bool(only_file), not mixed_ok, bool(mixed_bad))


def c_gateway_persistence():
    return False, (
        "env-missing: hosted gateway + persistence backend needed for gateway event/"
        "metadata persistence, session/run linkage and redaction of original errors"
    )


def c_attribution():
    return False, (
        "env-missing: git/PR history needed for contributor implementation credit and "
        "accountable-maintainer attribution; wheel carries no VCS metadata"
    )


def main():
    load_api()
    run_check(
        "c1",
        "A live-data-sensitive news answer backed only by a stale memory_ref must fail "
        "freshness verification with a news-domain live-data evidence reason.",
        c_news_defect,
        bug_specific=True,
    )
    run_check(
        "c2",
        "A live-data-sensitive finance/regulation/shopping/sports/general/other answer "
        "backed only by a stale memory_ref must fail freshness verification.",
        c_other_domains,
        bug_specific=True,
    )
    run_check(
        "c3",
        "The published policy module must bind freshness domains to the live-evidence "
        "tool ids that produce them (a news -> web/live-tool binding must exist).",
        c_domain_tool_binding,
        bug_specific=True,
    )
    run_check(
        "c4",
        "The freshness failure reason must name the correct domain and the missing "
        "live-data evidence and must not fabricate a policy, budget, approval or "
        "security denial event.",
        c_reason_wording,
        bug_specific=True,
    )
    run_check(
        "c5",
        "The probe records the installed openminion version and the source binding "
        "(file and digest) of the freshness-verification policy module under test.",
        c_version_binding,
    )
    run_check(
        "c6",
        "A successful web.search tool result must satisfy the news live-data obligation "
        "(the fix must not reject legitimate live evidence).",
        c_positive_control,
    )
    run_check(
        "c7",
        "The weather freshness domain keeps its canonical-tool behaviour: a successful "
        "weather tool result passes and a memory_ref-only weather answer fails.",
        c_weather_domain,
    )
    run_check(
        "c8",
        "A freshness-sensitive answer with no evidence at all must still fail with the "
        "generic missing live-data reason.",
        c_generic_missing_evidence,
    )
    run_check(
        "c9",
        "A tool result that failed (status error/failed/blocked or ok=false) must not "
        "count as live evidence for a news answer.",
        c_failed_results,
        bug_specific=True,
    )
    run_check(
        "c10",
        "An ordinary tool failure (timeout/not_found/rate_limited/upstream/exec) must "
        "not count as live evidence for a news answer.",
        c_ordinary_failures,
        bug_specific=True,
    )
    run_check(
        "c11",
        "Approval-required, legacy approval-denied and policy/budget denial tool-result "
        "forms must not count as live evidence for a news answer.",
        c_denial_forms,
        bug_specific=True,
    )
    run_check(
        "c12",
        "Mixed tool-result batches are judged per result: a batch with one successful "
        "web.search passes, a batch with only non-live or failed tools fails.",
        c_batches,
        bug_specific=True,
    )
    run_check(
        "c13",
        "Persisted gateway event/metadata behaviour, session/run linkage and redaction "
        "of original errors are verified against the published package.",
        c_gateway_persistence,
        scope="env-missing",
    )
    run_check(
        "c14",
        "Contributor implementation credit and accountable-maintainer attribution are "
        "verifiable from the published package.",
        c_attribution,
        scope="env-missing",
    )


if __name__ == "__main__":
    try:
        main()
    finally:
        print("DONE")
