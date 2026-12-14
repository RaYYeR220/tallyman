#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #478.

Issue #478: the freshness/grounding guard's `require_live_data` obligation was
satisfied with zero live evidence for the news/finance/regulation/shopping/sports
freshness domains, because `_has_freshness_domain_evidence()` short-circuited to
True whenever the domain string matched no canonical tool id (only 'weather' did).
A live-data-sensitive 'news' answer backed only by a stale `memory_ref` therefore
passed verification with no reasons.

The probe drives the public module named in the report
(`openminion.modules.brain.runtime.verification.policy.verify_freshness_answer`),
records the installed version / source binding, and checks the acceptance items
that can run without a hosted gateway.  No model, no network, no credentials,
no git checkout.
"""
from __future__ import annotations

import datetime as dt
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
TOOL_IDS = frozenset()

SUCCESS_STATUSES = ("success", "ok", "completed")
ORDINARY_FAILURE_STATUSES = (
    "not_found",
    "timeout",
    "rate_limited",
    "upstream_error",
    "exec_failed",
)
DENIAL_STATUSES = ("approval_required", "approval_denied", "policy_denied", "budget_denied")
FORBIDDEN_DENIAL_WORDS = (
    "policy_denied",
    "budget_denied",
    "approval_denied",
    "approval_required",
    "access denied",
    "policy denial",
    "security event",
)
LIVE_DOMAINS = ("news", "finance", "regulation", "shopping", "sports")

SHORT_CIRCUIT_RE = re.compile(
    r"if\s+not\s+_freshness_domain_has_canonical_tool\([^)]*\)\s*:\s*(?:#[^\n]*\n\s*)?return\s+True"
)
NEWS_BINDING_RE = re.compile(r"[\"']news[\"']\s*:")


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


def brief(reasons):
    if not reasons:
        return "no-reasons"
    return " / ".join(str(r) for r in reasons[:2])[:200]


# --------------------------------------------------------------- API loading


def _model_fields(cls):
    fields = getattr(cls, "model_fields", None)
    if fields is None:
        fields = getattr(cls, "__fields__", None)
    return fields or {}


def _is_required(field):
    if hasattr(field, "is_required"):
        try:
            return bool(field.is_required())
        except Exception:
            pass
    return bool(getattr(field, "required", False))


def _annotation(field):
    for attr in ("annotation", "outer_type_", "type_"):
        ann = getattr(field, attr, None)
        if ann is not None:
            return ann
    return None


def _default_for(annotation):
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _default_for(args[0]) if args else None
    if origin in (list, set, tuple, frozenset):
        return []
    if origin is dict:
        return {}
    if annotation is dt.datetime:
        return dt.datetime.now(dt.timezone.utc)
    if annotation is dt.date:
        return dt.date.today()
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
        if issubclass(annotation, dt.datetime):
            return dt.datetime.now(dt.timezone.utc)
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
    global POLICY, FRESH, ACTION_RESULT, TOOL_IDS
    POLICY = importlib.import_module("openminion.modules.brain.runtime.verification.policy")
    FRESH = importlib.import_module("openminion.modules.brain.schemas.freshness")
    try:
        from openminion.modules.tool.contracts.model_ids import ALL_MODEL_TOOL_IDS_SET

        TOOL_IDS = frozenset(ALL_MODEL_TOOL_IDS_SET)
    except Exception:
        TOOL_IDS = frozenset(getattr(POLICY, "ALL_MODEL_TOOL_IDS_SET", ()) or ())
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
            fields = set(_model_fields(cand))
            if "status" in fields and "memory_refs" in fields:
                ACTION_RESULT = cand
                break


def make_action_result(**kwargs):
    fields = _model_fields(ACTION_RESULT)
    data = {}
    for name, field in fields.items():
        if name in kwargs:
            continue
        if _is_required(field):
            data[name] = _default_for(_annotation(field))
    data.setdefault("command_id", "probe-command-id")
    data.update(kwargs)
    try:
        return ACTION_RESULT(**data)
    except Exception:
        try:
            return ACTION_RESULT.model_construct(**data)
        except Exception:
            return ACTION_RESULT.model_construct()


def domain_value(name):
    enum_cls = getattr(FRESH, "FreshnessDomain", None)
    if enum_cls is not None:
        try:
            return enum_cls(name)
        except Exception:
            pass
    return name


def make_contract(domain, time_sensitive=True, needs_live_data=True):
    fields = set(_model_fields(FRESH.FreshnessContract))
    data = {}
    if "domain" in fields:
        data["domain"] = domain_value(domain)
    if "time_sensitive" in fields:
        data["time_sensitive"] = time_sensitive
    if "needs_live_data" in fields:
        data["needs_live_data"] = needs_live_data
    return FRESH.FreshnessContract(**data)


def make_obligations(require_live_data=True):
    fields = set(_model_fields(FRESH.FreshnessObligations))
    data = {}
    if "require_live_data" in fields:
        data["require_live_data"] = require_live_data
    return FRESH.FreshnessObligations(**data)


def tool_result(name, status="success"):
    return {"tool_name": name, "status": status}


def reasons_for(domain, tool_results=None, memory_refs=None, require_live_data=True,
                needs_live_data=True, time_sensitive=True):
    contract = make_contract(domain, time_sensitive=time_sensitive, needs_live_data=needs_live_data)
    obligations = make_obligations(require_live_data=require_live_data)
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


def live_tool_candidates():
    cands = [i for i in sorted(TOOL_IDS)
             if any(k in i.lower() for k in ("search", "web", "news", "browse"))]
    return cands or ["web.search"]


def file_tool_candidates():
    live = set(live_tool_candidates())
    cands = [i for i in sorted(TOOL_IDS)
             if i not in live and any(k in i.lower() for k in ("file", "read", "fs", "doc"))]
    return cands or ["files.read"]


def policy_sha():
    try:
        with open(POLICY.__file__, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:12]
    except Exception:
        return "unavailable"


def package_news_binding_files():
    """Look for a freshness domain -> tool binding anywhere in the installed package."""
    hits = []
    scanned = 0
    for root in list(getattr(openminion, "__path__", []) or []):
        for dirpath, _dirnames, filenames in os.walk(root):
            for fname in filenames:
                if not fname.endswith(".py"):
                    continue
                path = os.path.join(dirpath, fname)
                try:
                    if os.path.getsize(path) > 2_000_000:
                        continue
                    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                        text = fh.read()
                except Exception:
                    continue
                scanned += 1
                if NEWS_BINDING_RE.search(text):
                    rel = os.path.relpath(path, root).replace("\\", "/")
                    hits.append(rel)
    return hits, scanned


# --------------------------------------------------------------- the checks


def c1():
    """Exact reproduction from the report: news + stale memory_ref only."""
    reasons = reasons_for("news", memory_refs=["stale-memory-rec-1"])
    return len(reasons) > 0, "reasons=%d accepted=%s %s" % (
        len(reasons), len(reasons) == 0, brief(reasons))


def c2():
    """Every live domain named in the issue must enforce the obligation."""
    accepted = []
    for dom in LIVE_DOMAINS:
        if not reasons_for(dom, memory_refs=["stale-memory-rec-1"]):
            accepted.append(dom)
    return not accepted, "rejected=%d/%d accepted=%s" % (
        len(LIVE_DOMAINS) - len(accepted), len(LIVE_DOMAINS), ",".join(accepted) or "none")


def c3():
    """Positive control: a genuine live web/search success satisfies the news domain."""
    ok = []
    for name in live_tool_candidates():
        for status in SUCCESS_STATUSES:
            if not reasons_for("news", tool_results=[tool_result(name, status)]):
                ok.append("%s/%s" % (name, status))
    return bool(ok), "live_web_accepted=%s candidates=%d" % (
        ",".join(ok[:3]) or "none", len(live_tool_candidates()))


def c4():
    """The installed policy source must not contain the pre-fix short-circuit."""
    src = inspect.getsource(POLICY)
    present = bool(SHORT_CIRCUIT_RE.search(src))
    hits, scanned = package_news_binding_files()
    return (not present), "pre_fix_shortcircuit=%s news_binding_files=%s scanned=%d sha=%s" % (
        "present" if present else "absent", ",".join(hits[:3]) or "none", scanned, policy_sha())


def c5():
    """Installed version / source binding must be recorded."""
    version = importlib_metadata.version("openminion")
    path = POLICY.__file__.replace("\\", "/")
    tail = "/".join(path.split("/")[-5:])
    sha = policy_sha()
    return bool(version) and sha != "unavailable", "openminion=%s policy_sha=%s path=.../%s" % (
        version, sha, tail)


def c6():
    """Weather binding must keep working (positive control, no regression)."""
    ids = [i for i in sorted(TOOL_IDS) if "weather" in i.lower()] or ["weather"]
    accepted = False
    for name in ids:
        for status in SUCCESS_STATUSES:
            if not reasons_for("weather", tool_results=[tool_result(name, status)]):
                accepted = True
    rejected = len(reasons_for("weather", memory_refs=["stale-memory-rec-1"])) > 0
    return accepted and rejected, "weather_tool_accepted=%s memory_only_rejected=%s ids=%s" % (
        accepted, rejected, ",".join(ids[:3]))


def c7():
    """Ordinary NOT_FOUND/TIMEOUT/RATE_LIMITED/upstream/exec failures are not live evidence."""
    accepted = []
    for status in ORDINARY_FAILURE_STATUSES:
        for name in live_tool_candidates():
            if not reasons_for("news", tool_results=[tool_result(name, status)]):
                accepted.append(status)
                break
    return not accepted, "rejected=%d/%d accepted=%s" % (
        len(ORDINARY_FAILURE_STATUSES) - len(accepted), len(ORDINARY_FAILURE_STATUSES),
        ",".join(accepted) or "none")


def c8():
    """Ordinary failures must not be turned into an invented policy/approval/budget denial."""
    texts = []
    for status in ORDINARY_FAILURE_STATUSES:
        for name in live_tool_candidates():
            texts.extend(reasons_for("news", tool_results=[tool_result(name, status)]))
    joined = " | ".join(str(t) for t in texts).lower()
    hits = [w for w in FORBIDDEN_DENIAL_WORDS if w in joined]
    return not hits, "reasons=%d invented_denial_words=%s %s" % (
        len(texts), ",".join(hits) or "none", brief(texts))


def c9():
    """Mixed batches: one live success carries the batch; a non-live-only batch does not."""
    live_ids = live_tool_candidates()
    file_ids = file_tool_candidates()
    mixed_accepted = False
    for name in live_ids:
        for status in SUCCESS_STATUSES:
            batch = [tool_result(name, status)]
            if file_ids:
                batch.append(tool_result(file_ids[0], "timeout"))
            if not reasons_for("news", tool_results=batch):
                mixed_accepted = True
                break
        if mixed_accepted:
            break
    file_only_rejected = False
    for fid in file_ids:
        if reasons_for("news", tool_results=[tool_result(fid, "success")]):
            file_only_rejected = True
            break
    return mixed_accepted and file_only_rejected, (
        "mixed_with_live_accepted=%s file_only_rejected=%s live=%s file=%s" % (
            mixed_accepted, file_only_rejected, ",".join(live_ids[:2]), ",".join(file_ids[:2])))


def c10():
    """Approval-required / approval-denied / policy- or budget-denied results are not live evidence."""
    accepted = []
    for status in DENIAL_STATUSES:
        for name in live_tool_candidates():
            if not reasons_for("news", tool_results=[tool_result(name, status)]):
                accepted.append(status)
                break
    return not accepted, "rejected=%d/%d accepted=%s" % (
        len(DENIAL_STATUSES) - len(accepted), len(DENIAL_STATUSES), ",".join(accepted) or "none")


def c11():
    """A contract that needs no live data must still verify (no over-blocking)."""
    reasons = reasons_for("news", require_live_data=False, needs_live_data=False,
                          time_sensitive=False)
    return len(reasons) == 0, "reasons=%d %s" % (len(reasons), brief(reasons))


def c12():
    """Gateway event/metadata persistence, session/run linkage, redaction of original errors."""
    return False, ("env-missing: hosted gateway + persistence backend needed for gateway "
                   "event/metadata persistence, session/run linkage and redaction of original "
                   "errors; not available in this wheel-only environment")


def c13():
    """Contributor implementation credit / accountable maintainer attribution."""
    return False, ("env-missing: git/PR history needed for contributor implementation credit "
                   "(PR #796, head c68817ea) and accountable-maintainer attribution; the "
                   "installed wheel carries no VCS metadata")


def main():
    load_api()
    run_check("c1",
              "A live-data-sensitive news answer backed only by a stale memory_ref must fail "
              "freshness verification with a missing news-domain live-data reason.",
              c1, bug_specific=True)
    run_check("c2",
              "The require_live_data obligation must also be enforced for the finance, "
              "regulation, shopping and sports freshness domains.",
              c2, bug_specific=True)
    run_check("c3",
              "A news answer backed by a genuine successful live web/search tool result must be "
              "accepted, i.e. the news domain must resolve to the live web tool.",
              c3)
    run_check("c4",
              "The installed policy module must not contain the pre-fix short-circuit that "
              "accepts a freshness domain with no canonical tool id as live evidence.",
              c4, bug_specific=True)
    run_check("c5",
              "The installed openminion version and the source binding of the freshness "
              "policy module must be recorded.",
              c5)
    run_check("c6",
              "The weather freshness binding must keep working: a successful weather tool "
              "result is accepted and a memory-only answer is rejected.",
              c6)
    run_check("c7",
              "Ordinary NOT_FOUND/TIMEOUT/RATE_LIMITED/upstream/exec tool failures must not "
              "count as live evidence for a news answer.",
              c7, bug_specific=True)
    run_check("c8",
              "Ordinary tool failures must not be reported as an invented policy, approval or "
              "budget denial.",
              c8)
    run_check("c9",
              "Mixed tool batches must be handled correctly: a batch with one live success "
              "plus one failure is accepted, a batch with only non-live results is rejected.",
              c9, bug_specific=True)
    run_check("c10",
              "Approval-required and approval-denied tool results must not count as live "
              "evidence for a news answer.",
              c10, bug_specific=True)
    run_check("c11",
              "A freshness contract that does not require live data must still verify "
              "successfully, so the fix does not over-block.",
              c11)
    run_check("c12",
              "Persisted gateway event/metadata behaviour, session/run linkage and redaction "
              "of original errors must be verified.",
              c12, scope="env-missing")
    run_check("c13",
              "Contributor implementation credit and accountable-maintainer attribution must "
              "be verified.",
              c13, scope="env-missing")
    sys.stdout.write("DONE\n")
    sys.stdout.flush()


try:
    main()
except Exception as exc:  # noqa: BLE001
    sys.stdout.write("CHECK " + json.dumps({
        "id": "c0", "claim": "probe bootstrap", "pass": False,
        "observed": "FATAL %s: %s" % (type(exc).__name__, exc),
        "bug_specific": False, "scope": "here"}) + "\n")
    sys.stdout.write("DONE\n")
    sys.stdout.flush()
