#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #478.

The freshness/grounding guard (openminion.modules.brain.runtime.verification.policy
-> verify_freshness_answer) must require real live evidence for the news/finance/
regulation/shopping/sports freshness domains. Before the fix a news answer backed
only by a stale memory_ref passed the require_live_data obligation because
_has_freshness_domain_evidence() returned True whenever the domain string had no
canonical tool id (only 'weather' did).

The probe is pure policy logic: no model, no network, no credentials.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata as importlib_metadata
import json
import os
import pkgutil
import re
import sys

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


def load_api():
    global POLICY, FRESH, ACTION_RESULT
    POLICY = importlib.import_module("openminion.modules.brain.runtime.verification.policy")
    FRESH = importlib.import_module("openminion.modules.brain.schemas.freshness")
    ar = getattr(POLICY, "ActionResult", None)
    if ar is None:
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
                ar = cand
                break
    ACTION_RESULT = ar


def reasons_for(domain, tool_results=None, memory_refs=None):
    """Call the public freshness verifier exactly like the issue reproduction does."""
    contract = FRESH.FreshnessContract(domain=domain, time_sensitive=True, needs_live_data=True)
    obligations = FRESH.FreshnessObligations(require_live_data=True)
    kwargs = {}
    if tool_results is not None:
        kwargs["outputs"] = {"tool_results": tool_results}
    if memory_refs is not None:
        kwargs["memory_refs"] = memory_refs
    action_result = ACTION_RESULT(status="success", **kwargs)
    return POLICY.verify_freshness_answer(
        contract=contract,
        obligations=obligations,
        answer="candidate answer text",
        action_result=action_result,
    )


def ok_tool(name="web.search", status="success"):
    return {"tool_name": name, "status": status}


def domain_failed(domain):
    """A domain answer backed only by a stale memory ref must be rejected."""
    reasons = reasons_for(domain, memory_refs=["stale-memory-rec-1"])
    text = " | ".join(reasons).lower()
    return bool(reasons) and domain in text and "live-data" in text, reasons


# ---------------------------------------------------------------- checks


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
    ok, reasons = domain_failed("news")
    return ok, "reasons=%s" % (reasons,)


def c3_named_domains():
    detail = []
    ok = True
    for domain in ("finance", "regulation", "shopping", "sports"):
        good, reasons = domain_failed(domain)
        ok = ok and good
        detail.append("%s=%s" % (domain, reasons))
    return ok, "; ".join(detail)


def c4_general_other():
    detail = []
    ok = True
    for domain in ("general", "other"):
        reasons = reasons_for(domain, memory_refs=["stale-memory-rec-1"])
        good = bool(reasons)
        ok = ok and good
        detail.append("%s=%s" % (domain, reasons))
    return ok, "; ".join(detail)


def c5_positive_control():
    reasons = reasons_for("news", tool_results=[ok_tool("web.search")])
    return (not reasons), "reasons=%s" % (reasons,)


def c6_weather():
    with_tool = reasons_for("weather", tool_results=[ok_tool("weather")])
    memory_only = reasons_for("weather", memory_refs=["stale-memory-rec-1"])
    ok = (not with_tool) and bool(memory_only)
    return ok, "with_weather_tool=%s memory_only=%s" % (with_tool, memory_only)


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
    for status in ("timeout", "not_found", "rate_limited", "upstream_error"):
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
    root = os.path.dirname(os.path.abspath(openminion.__file__))
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", "tests", "test"}]
        for name in filenames:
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
            if not re.search(r"""(?:['"]news['"]\s*:|FreshnessDomain\.NEWS)""", text):
                continue
            rel = os.path.relpath(path, root).replace("\\", "/")
            line = ""
            for raw in text.splitlines():
                if re.search(r"web[._]search", raw) and re.search(r"news", raw, re.I):
                    line = raw.strip()[:110]
                    break
            hits.append("%s :: %s" % (rel, line))
            if len(hits) >= 3:
                break
        if len(hits) >= 3:
            break
    if hits:
        return True, "domain->tool mapping present: %s" % " ; ".join(hits)
    return False, "no freshness-domain->web.search mapping found in installed openminion package"


def c12_reason_wording():
    reasons = reasons_for("news", memory_refs=["stale-memory-rec-1"])
    text = " | ".join(reasons)
    lowered = text.lower()
    forbidden = [w for w in ("policy", "denied", "denial", "security", "budget", "approval", "quota") if w in lowered]
    ok = bool(reasons) and "news" in lowered and "live-data" in lowered and not forbidden
    return ok, "reasons=%s forbidden=%s" % (reasons, forbidden)


def c13_gateway_persistence():
    return False, (
        "env-missing: persisted gateway event/metadata, session/run linkage and "
        "redaction of original errors need the hosted gateway + persistence backend, "
        "not observable from the published wheel in this sandbox"
    )


def c14_attribution():
    return False, (
        "env-missing: contributor implementation credit / accountable maintainer "
        "attribution lives in git/PR history, the published wheel carries no VCS "
        "metadata, so it cannot be verified here"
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
        "must fail freshness verification instead of silently passing the live-data obligation.",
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
        "An ordinary tool failure status (timeout/not_found/rate_limited/upstream_error) "
        "must not count as live evidence for a news answer.",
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
        "news -> web.search mapping exists in the published source).",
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
        "Persisted gateway event/metadata behaviour, session/run linkage and redaction of "
        "original errors are verified against the published package.",
        c13_gateway_persistence,
        scope="env-missing",
    )
    run_check(
        "c14",
        "Contributor implementation credit and accountable-maintainer attribution are "
        "verifiable from the published package.",
        c14_attribution,
        scope="env-missing",
    )


if __name__ == "__main__":
    try:
        main()
    finally:
        print("DONE")
