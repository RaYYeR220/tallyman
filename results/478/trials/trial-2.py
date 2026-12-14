#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #478.

The freshness/grounding guard (openminion.modules.brain.runtime.verification.policy
-> verify_freshness_answer) must require real live evidence for the news/finance/
regulation/shopping/sports freshness domains. Before the fix a news answer backed
only by a stale memory_ref passed the require_live_data obligation because
_has_freshness_domain_evidence() returned True whenever the domain string had no
canonical tool id (only 'weather' matched a canonical tool id).

The probe exercises the published package's freshness-verification policy directly:
no model, no network, no credentials, no git checkout.
"""
from __future__ import annotations

import enum
import hashlib
import importlib
import importlib.metadata as importlib_metadata
import json
import os
import pkgutil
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
    """Best-effort default for a required pydantic field of unknown shape."""
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if not args:
            return None
        return _default_for(args[0])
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
    """Resolve the modules/classes the issue names, from the installed package."""
    global POLICY, FRESH, ACTION_RESULT
    POLICY = importlib.import_module("openminion.modules.brain.runtime.verification.policy")
    FRESH = importlib.import_module("openminion.modules.brain.schemas.freshness")
    ACTION_RESULT = getattr(POLICY, "ActionResult", None)
    if ACTION_RESULT is None:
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
    """Build an ActionResult, filling any required fields the model declares."""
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


def ok_tool(name="web.search", status="success"):
    return {"tool_name": name, "status": status}


def memory_only(domain):
    """A domain answer backed only by a stale memory ref."""
    return reasons_for(domain, memory_refs=["stale-memory-rec-1"])


def domain_rejected(domain):
    reasons = memory_only(domain)
    text = " | ".join(reasons).lower()
    return bool(reasons) and domain in text and "live-data" in text, reasons


# --------------------------------------------------------------- checks


def c1_binding():
    dist = "unknown"
    try:
        dist = importlib_metadata.version("openminion")
    except Exception as exc:  # noqa: BLE001
        dist = "metadata-error:%s" % exc
    mod_version = getattr(openminion, "__version__", None)
    path = os.path.abspath(POLICY.__file__)
    with open(path, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    rel = path
    for marker in ("site-packages", "site-packages\\"):
        if marker in rel:
            rel = rel.split(marker, 1)[1]
            break
    ok = (dist == mod_version) and os.path.isfile(path)
    return ok, "version=%s module_version=%s file=%s sha256=%s" % (
        dist, mod_version, rel.replace("\\", "/"), sha[:12])


def c2_news():
    ok, reasons = domain_rejected("news")
    return ok, "reasons=%s" % (reasons,)


def c3_named_domains():
    detail = []
    ok = True
    for domain in ("finance", "regulation", "shopping", "sports"):
        good, reasons = domain_rejected(domain)
        ok = ok and good
        detail.append("%s=%s" % (domain, reasons))
    return ok, "; ".join(detail)


def c4_general_other():
    detail = []
    ok = True
    for domain in ("general", "other"):
        reasons = memory_only(domain)
        good = bool(reasons)
        ok = ok and good
        detail.append("%s=%s" % (domain, reasons))
    return ok, "; ".join(detail)


def c5_positive_control():
    reasons = reasons_for("news", tool_results=[ok_tool("web.search")])
    return (not reasons), "reasons=%s" % (reasons,)


def c6_weather():
    with_tool = reasons_for("weather", tool_results=[ok_tool("weather")])
    mem_only = memory_only("weather")
    ok = (not with_tool) and bool(mem_only)
    return ok, "with_weather_tool=%s memory_only=%s" % (with_tool, mem_only)


def c7_failed_results():
    detail = []
    ok = True
    samples = [
        ok_tool("web.search", "error"),
        ok_tool("web.search", "failed"),
        ok_tool("web.search", "blocked"),
        {"tool_name": "web.search", "status": "error", "ok": False},
    ]
    for item in samples:
        reasons = reasons_for("news", tool_results=[item])
        good = bool(reasons)
        ok = ok and good
        detail.append("%s->%s" % (item.get("status"), bool(reasons)))
    return ok, "; ".join(detail)


def c8_ordinary_failures():
    detail = []
    ok = True
    for status in ("timeout", "not_found", "rate_limited", "upstream_error", "exec_failed"):
        reasons = reasons_for("news", tool_results=[ok_tool("web.search", status)])
        good = bool(reasons)
        ok = ok and good
        detail.append("%s->%s" % (status, bool(reasons)))
    return ok, "; ".join(detail)


def c9_unrelated_tool():
    reasons = reasons_for("news", tool_results=[ok_tool("file.read")])
    return bool(reasons), "reasons=%s" % (reasons,)


def c10_mixed_batch():
    good_batch = reasons_for(
        "news",
        tool_results=[ok_tool("web.search", "error"), ok_tool("web.search")],
    )
    bad_batch = reasons_for(
        "news",
        tool_results=[ok_tool("web.search", "error"), ok_tool("file.read")],
    )
    ok = (not good_batch) and bool(bad_batch)
    return ok, "with_success=%s without_live=%s" % (good_batch, bad_batch)


def c11_mapping_present():
    """Source-level binding: does the installed package map freshness domains to live tools?"""
    root = os.path.dirname(os.path.abspath(openminion.__file__))
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", "tests", "test", "docs"}]
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except Exception:
                continue
            if not re.search(r"web[._]search", text):
                continue
            if "Freshness" not in text and "freshness" not in text:
                continue
            rel = os.path.relpath(path, root).replace("\\", "/")
            snippet = ""
            for raw in text.splitlines():
                if re.search(r"web[._]search", raw) and re.search(r"news|NEWS|domain", raw):
                    snippet = raw.strip()[:120]
                    break
            hits.append("%s :: %s" % (rel, snippet or "(web+news in same file)"))
            if len(hits) >= 3:
                break
        if len(hits) >= 3:
            break
    if hits:
        return True, "freshness-domain -> web.search binding present: %s" % " ; ".join(hits)
    return False, "no freshness-domain -> web.search binding found in the installed openminion package"


def c12_reason_wording():
    reasons = memory_only("news")
    text = " | ".join(reasons)
    lowered = text.lower()
    forbidden = [w for w in ("policy", "denied", "denial", "security", "budget", "approval", "quota") if w in lowered]
    ok = bool(reasons) and "news" in lowered and "live-data" in lowered and not forbidden
    return ok, "reasons=%s fabricated_event_words=%s" % (reasons, forbidden)


def c13_domain_matrix():
    """Record the observable live-data obligation for every freshness domain."""
    rows = []
    for domain in ("general", "finance", "news", "weather", "regulation", "shopping", "sports", "other"):
        mem = memory_only(domain)
        live = reasons_for(
            domain,
            tool_results=[ok_tool("weather" if domain == "weather" else "web.search")],
        )
        rows.append("%s:mem_only=%s/live_ok=%s" % (domain, bool(mem), not live))
    return True, "; ".join(rows)


def c14_gateway_persistence():
    return False, (
        "env-missing: persisted gateway event/metadata, session/run linkage and "
        "redaction of original errors need the hosted gateway + persistence backend; "
        "not observable from the published wheel in this sandbox"
    )


def c15_policy_denials():
    return False, (
        "env-missing: real policy/budget denials (correct source/facts), "
        "approval-required and legacy approval-denied tool-result forms need the hosted "
        "gateway approval/budget stores; not observable from the published wheel here"
    )


def c16_attribution():
    return False, (
        "env-missing: contributor implementation credit and accountable-maintainer "
        "attribution live in git/PR history; the published wheel carries no VCS metadata"
    )


def main():
    load_api()
    run_check(
        "c1",
        "The probe records the installed openminion version and the source binding of "
        "the freshness-verification policy module under test.",
        c1_binding,
    )
    run_check(
        "c2",
        "A live-data-sensitive news answer backed only by a stale memory_ref must fail "
        "freshness verification with a news-domain live-data evidence reason.",
        c2_news,
        bug_specific=True,
    )
    run_check(
        "c3",
        "A live-data-sensitive finance/regulation/shopping/sports answer backed only by "
        "a stale memory_ref must fail freshness verification for that domain.",
        c3_named_domains,
        bug_specific=True,
    )
    run_check(
        "c4",
        "A live-data-sensitive general/other answer backed only by a stale memory_ref "
        "must not silently satisfy the live-data obligation.",
        c4_general_other,
        bug_specific=True,
    )
    run_check(
        "c5",
        "A successful web.search tool result must satisfy the news live-data obligation "
        "(the fix must not reject legitimate live evidence).",
        c5_positive_control,
    )
    run_check(
        "c6",
        "The weather freshness domain keeps its canonical-tool behaviour: a successful "
        "weather tool result passes and a memory_ref-only weather answer fails.",
        c6_weather,
    )
    run_check(
        "c7",
        "A tool result that failed (status error/failed/blocked or ok=false) must not "
        "count as live evidence for a news answer.",
        c7_failed_results,
        bug_specific=True,
    )
    run_check(
        "c8",
        "An ordinary tool failure status (timeout/not_found/rate_limited/upstream_error/"
        "exec_failed) must not count as live evidence for a news answer.",
        c8_ordinary_failures,
        bug_specific=True,
    )
    run_check(
        "c9",
        "A successful result from a non-live tool (file.read) must not satisfy the news "
        "live-data obligation.",
        c9_unrelated_tool,
        bug_specific=True,
    )
    run_check(
        "c10",
        "Mixed tool-result batches are judged per result: a batch containing one "
        "successful web.search passes, a batch with no live web evidence fails.",
        c10_mixed_batch,
        bug_specific=True,
    )
    run_check(
        "c11",
        "The installed package binds freshness domains to live-evidence tool ids (a "
        "news -> web.search binding exists in the published source).",
        c11_mapping_present,
        bug_specific=True,
    )
    run_check(
        "c12",
        "The freshness failure reason names the correct domain and the missing live-data "
        "evidence and does not fabricate a policy, budget, approval or security denial event.",
        c12_reason_wording,
        bug_specific=True,
    )
    run_check(
        "c13",
        "The live-data obligation outcome for every freshness domain is recorded so the "
        "domain coverage of the published fix can be compared release by release.",
        c13_domain_matrix,
    )
    run_check(
        "c14",
        "Persisted gateway event/metadata behaviour, session/run linkage and redaction of "
        "original errors are verified against the published package.",
        c14_gateway_persistence,
        scope="env-missing",
    )
    run_check(
        "c15",
        "Real policy/budget denials and approval-required / legacy approval-denied "
        "tool-result forms are verified against the published package.",
        c15_policy_denials,
        scope="env-missing",
    )
    run_check(
        "c16",
        "Contributor implementation credit and accountable-maintainer attribution are "
        "verifiable from the published package.",
        c16_attribution,
        scope="env-missing",
    )


if __name__ == "__main__":
    try:
        main()
    finally:
        print("DONE")
