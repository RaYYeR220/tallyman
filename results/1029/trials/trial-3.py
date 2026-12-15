#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #1029.

Verifies that the *published* openminion package projects durable
``approval.requested`` / ``approval.resolved`` session events as approval
entries in the session timeline (text path and JSON path): pending/applied/
denied/expired/cancelled labels, canonical ids and ordering, legacy and
unrelated-event neighbours intact, no raw consent preview or raw arguments in
the output, and approval facts never presented as proof of tool execution.
"""
from __future__ import annotations

import dataclasses
import importlib.metadata
import json

from openminion.cli.presentation import session_timeline as st
from openminion.modules.storage.runtime.session_store import EventRecord

SESSION = "sess-1"
TOOL_NAME = "file.write"
CONSENT_SENTINEL = "SYNTHETIC-CONSENT-PREVIEW-SECRET"
ARGS_SENTINEL = "SYNTHETIC-RAW-ARGUMENTS-SECRET"
OUTCOMES = (
    ("applied", "allow_once"),
    ("denied", "deny"),
    ("expired", None),
    ("cancelled", None),
)
TEXT_VARIANTS = {
    "pending": ("pending",),
    "applied": ("applied", "apply"),
    "denied": ("denied", "deny"),
    "expired": ("expired", "expire"),
    "cancelled": ("cancelled", "canceled", "cancel"),
}


# --------------------------------------------------------------------- output
def emit(cid, claim, passed, observed, bug_specific, scope="here"):
    rec = {
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(rec, ensure_ascii=False), flush=True)


def run(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        observed = fn()
    except Exception as exc:  # probe contract: record failure and continue
        emit(cid, claim, False, "%s: %s" % (type(exc).__name__, exc), bug_specific, scope)
    else:
        emit(cid, claim, True, observed, bug_specific, scope)


# ---------------------------------------------------------- entry accessors
def _get(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def ekind(e):
    return str(_get(e, "kind", default="") or "")


def estatus(e):
    return str(_get(e, "status", default="") or "")


def eactor(e):
    return str(_get(e, "actor", default="") or "")


def esummary(e):
    return str(_get(e, "summary", default="") or "")


def id_candidates(e):
    vals = []
    for name in ("canonical_event_id", "canonical_id", "logical_id", "id", "entry_id", "event_id", "key"):
        value = _get(e, name, default=None)
        if value in (None, ""):
            continue
        text = str(value)
        if text not in vals:
            vals.append(text)
    return vals


def eseq(e):
    for name in ("seq", "index", "position", "order", "ordinal", "n"):
        value = _get(e, name, default=None)
        if isinstance(value, int):
            return value
    return None


# --------------------------------------------------------- event construction
def canonical_id(approval_id, phase):
    try:
        from openminion.modules.session.approval import approval_canonical_event_id

        return approval_canonical_event_id(approval_id, phase)
    except Exception:
        return "approval:%s:%s" % (approval_id, phase)


def _canonicalise(raw, phase):
    """Use the package's canonical payload builder when its API is available."""
    try:
        from openminion.modules.session.approval import build_approval_event_payload
    except Exception:
        return raw
    attempts = (
        {"phase": phase, "payload": raw, "session_id": SESSION, "agent_id": "cordoctor"},
        {"phase": phase, "payload": raw, "session_id": SESSION},
        {"phase": phase, "payload": raw},
    )
    for kwargs in attempts:
        try:
            built = build_approval_event_payload(**kwargs)
        except TypeError:
            continue
        except Exception:
            break
        if isinstance(built, dict) and built:
            merged = dict(built)
            for key, value in raw.items():
                merged.setdefault(key, value)
            merged["consent_preview"] = raw["consent_preview"]
            merged["arguments"] = ARGS_SENTINEL
            return merged
        break
    return raw


def requested_payload(approval_id):
    raw = {
        "phase": "requested",
        "approval_id": approval_id,
        "session_id": SESSION,
        "trace_id": "trace-" + approval_id,
        "agent_id": "cordoctor",
        "tool_name": TOOL_NAME,
        "consent_preview": "Write " + CONSENT_SENTINEL + " to the target file",
        "arguments": ARGS_SENTINEL,
        "requested_at": "2026-03-22T10:00:02+00:00",
        "expires_at": "2026-03-22T10:05:02+00:00",
    }
    return _canonicalise(raw, "requested")


def resolved_payload(approval_id, outcome, decision):
    raw = {
        "phase": "resolved",
        "approval_id": approval_id,
        "session_id": SESSION,
        "trace_id": "trace-" + approval_id,
        "agent_id": "cordoctor",
        "tool_name": TOOL_NAME,
        "consent_preview": "Write " + CONSENT_SENTINEL + " to the target file",
        "arguments": ARGS_SENTINEL,
        "resolved_at": "2026-03-22T10:00:07+00:00",
        "outcome": outcome,
        "approval_outcome": outcome,
    }
    if decision is not None:
        raw["decision"] = decision
        raw["approval_decision"] = decision
    return _canonicalise(raw, "resolved")


def make_event(idx, event_type, payload, created_at, canonical_event_id=None):
    kwargs = {
        "id": idx,
        "session_id": SESSION,
        "event_type": event_type,
        "payload": payload,
        "created_at": created_at,
        "canonical_event_id": canonical_event_id,
    }
    try:
        return EventRecord(**kwargs)
    except TypeError:
        fields = dataclasses.fields(EventRecord)
        names = [f.name for f in fields]

        def pick(*candidates):
            for candidate in candidates:
                if candidate in names:
                    return candidate
            return None

        data = {}
        mapping = {
            pick("id", "event_id", "row_id"): idx,
            pick("session_id", "session"): SESSION,
            pick("event_type", "type", "name"): event_type,
            pick("payload", "data", "body"): payload,
            pick("created_at", "timestamp", "ts", "created"): created_at,
            pick("canonical_event_id", "canonical_id", "logical_id", "event_key"): canonical_event_id,
        }
        for key, value in mapping.items():
            if key is not None:
                data[key] = value
        for field in fields:
            if (
                field.name not in data
                and field.default is dataclasses.MISSING
                and field.default_factory is dataclasses.MISSING
            ):
                data[field.name] = None
        return EventRecord(**data)


def durable_pair(approval_id, outcome="applied", decision="allow_once", base=10):
    requested = make_event(
        base,
        "approval.requested",
        requested_payload(approval_id),
        "2026-03-22T10:00:02+00:00",
        canonical_id(approval_id, "requested"),
    )
    resolved = make_event(
        base + 1,
        "approval.resolved",
        resolved_payload(approval_id, outcome, decision),
        "2026-03-22T10:00:07+00:00",
        canonical_id(approval_id, "resolved"),
    )
    return requested, resolved


# ----------------------------------------------------------- timeline access
def build(events):
    events = list(events)
    try:
        return list(st.build_timeline(events=events))
    except TypeError:
        return list(st.build_timeline(events=events, session_id=SESSION))


def find_by_canonical(entries, approval_id, phase):
    want = canonical_id(approval_id, phase)
    for entry in entries:
        if any(want in candidate for candidate in id_candidates(entry)):
            return entry
    return None


def find_by_source(entries, event_type):
    for entry in entries:
        if any(event_type in candidate for candidate in id_candidates(entry)):
            return entry
    for entry in entries:
        if event_type in esummary(entry):
            return entry
    return None


def render_text(entries):
    """Exercise the package's timeline text renderer."""
    names = []
    for name in dir(st):
        if name.startswith("__"):
            continue
        obj = getattr(st, name, None)
        if not callable(obj):
            continue
        low = name.lower()
        if "render" in low or "format" in low or "text" in low or "print" in low:
            names.append(name)
    errors = []
    for name in names:
        fn = getattr(st, name)
        for kwargs in ({}, {"session_id": SESSION}, {"limit": 100}, {"fmt": "text"}):
            try:
                out = fn(entries, **kwargs)
            except TypeError as exc:
                errors.append("%s: %s" % (name, exc))
                continue
            except Exception as exc:
                errors.append("%s: %s" % (name, type(exc).__name__))
                continue
            if isinstance(out, str) and out.strip():
                return out, name
            if out is not None and not isinstance(out, str):
                return str(out), name
    raise RuntimeError("no timeline text renderer found (%s)" % ("; ".join(errors)[:200] or "no candidates"))


def _parse_jsonish(out):
    if isinstance(out, str):
        try:
            return json.loads(out)
        except Exception:
            return None
    if isinstance(out, (dict, list)):
        return out
    return None


def _rows(parsed):
    if isinstance(parsed, dict):
        for key in ("entries", "timeline", "rows", "items", "events"):
            value = parsed.get(key)
            if isinstance(value, list):
                return value
        return [parsed]
    if isinstance(parsed, list):
        return parsed
    return []


def _has_kind(parsed):
    for row in _rows(parsed):
        if isinstance(row, dict) and ("kind" in row or "status" in row):
            return True
        if not isinstance(row, dict) and _get(row, "kind", default=None):
            return True
    return False


def json_view(entries):
    """Exercise the package's own JSON projection of the timeline."""
    candidates = []
    for name in dir(st):
        if name.startswith("__"):
            continue
        obj = getattr(st, name, None)
        if not callable(obj):
            continue
        low = name.lower()
        if any(token in low for token in ("json", "dict", "payload", "serial", "export", "dump")):
            candidates.append(name)
    candidates.sort(key=lambda n: (0 if "json" in n.lower() else 1, 1 if n.startswith("_") else 0, n))
    errors = []
    for name in candidates:
        fn = getattr(st, name)
        for kwargs in ({}, {"entries": entries}, {"timeline": entries}, {"events": entries}):
            try:
                out = fn(entries, **kwargs) if kwargs else fn(entries)
            except TypeError as exc:
                errors.append("%s: %s" % (name, exc))
                continue
            except Exception as exc:
                errors.append("%s: %s" % (name, type(exc).__name__))
                continue
            parsed = _parse_jsonish(out)
            if parsed is not None and _has_kind(parsed):
                return parsed, name
            errors.append("%s: unusable output" % name)
    # per-entry serialisation shipped by the package
    for method in ("to_dict", "as_dict", "to_json", "as_json"):
        rows = []
        usable = True
        for entry in entries:
            fn = getattr(entry, method, None)
            if not callable(fn):
                usable = False
                break
            try:
                value = fn()
            except Exception:
                usable = False
                break
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except Exception:
                    usable = False
                    break
            rows.append(value)
        if usable and rows and _has_kind(rows):
            return rows, "entry.%s()" % method
    for kwargs in ({"fmt": "json"}, {"format": "json"}, {"as_json": True}, {"json": True}, {"output": "json"}):
        try:
            out = st.render_timeline(entries, **kwargs)
        except Exception as exc:
            errors.append("render_timeline(%s): %s" % (list(kwargs)[0], type(exc).__name__))
            continue
        parsed = _parse_jsonish(out)
        if parsed is not None and _has_kind(parsed):
            return parsed, "render_timeline(%s=json)" % list(kwargs)[0]
    raise RuntimeError(
        "no timeline JSON projection found; candidates=%s errors=%s"
        % (",".join(candidates)[:120], "; ".join(errors)[:120])
    )


def row_field(row, *names):
    if isinstance(row, dict):
        for name in names:
            if name in row and row[name] not in (None, ""):
                return str(row[name])
        return ""
    for name in names:
        value = _get(row, name, default=None)
        if value not in (None, ""):
            return str(value)
    return ""


# ------------------------------------------------------------------- checks
def check_installed_artifact():
    version = importlib.metadata.version("openminion")
    return "installed artifact openminion==%s at %s" % (version, st.__file__.rsplit("openminion", 1)[0] + "openminion")


def check_requested_pending():
    requested, _ = durable_pair("apr-10")
    entries = build([requested])
    assert len(entries) == 1, "expected 1 timeline entry, got %d" % len(entries)
    entry = entries[0]
    assert ekind(entry) == "approval", "kind=%r (expected 'approval')" % ekind(entry)
    assert estatus(entry) == "pending", "status=%r (expected 'pending')" % estatus(entry)
    return "kind=%s status=%s summary=%r" % (ekind(entry), estatus(entry), esummary(entry))


def check_resolved_applied():
    requested, resolved = durable_pair("apr-11", "applied", "allow_once")
    entries = build([requested, resolved])
    entry = find_by_canonical(entries, "apr-11", "resolved")
    assert entry is not None, "no timeline entry for canonical id %s" % canonical_id("apr-11", "resolved")
    assert ekind(entry) == "approval", "kind=%r (expected 'approval')" % ekind(entry)
    assert estatus(entry) == "applied", "status=%r (expected 'applied')" % estatus(entry)
    assert TOOL_NAME in esummary(entry), "summary %r lacks tool name %r" % (esummary(entry), TOOL_NAME)
    return "kind=%s status=%s summary=%r" % (ekind(entry), estatus(entry), esummary(entry))


def check_outcome_labels():
    seen = []
    for index, (outcome, decision) in enumerate(OUTCOMES):
        approval_id = "apr-2%d" % index
        requested, resolved = durable_pair(approval_id, outcome, decision, base=20 + index * 2)
        entries = build([requested, resolved])
        entry = find_by_canonical(entries, approval_id, "resolved")
        assert entry is not None, "%s: no timeline entry for %s" % (outcome, canonical_id(approval_id, "resolved"))
        assert ekind(entry) == "approval", "%s: kind=%r (expected 'approval')" % (outcome, ekind(entry))
        assert estatus(entry) == outcome, "%s: status=%r (expected %r)" % (outcome, estatus(entry), outcome)
        seen.append("%s->%s" % (outcome, estatus(entry)))
    return "status labels: " + ", ".join(seen)


def check_actor_policy():
    requested, resolved = durable_pair("apr-30")
    entries = build([requested, resolved])
    for entry in entries:
        assert ekind(entry) == "approval", "kind=%r (expected 'approval')" % ekind(entry)
        assert eactor(entry) == "policy", "actor=%r (expected 'policy')" % eactor(entry)
    return "actor=policy for %d approval entries" % len(entries)


def check_canonical_ids_and_order():
    requested, resolved = durable_pair("apr-40")
    entries = build([requested, resolved])
    assert len(entries) == 2, "expected 2 timeline entries, got %d" % len(entries)
    want_requested = canonical_id("apr-40", "requested")
    want_resolved = canonical_id("apr-40", "resolved")
    for entry in entries:
        assert ekind(entry) == "approval", "kind=%r (expected 'approval')" % ekind(entry)
    first = id_candidates(entries[0])
    second = id_candidates(entries[1])
    assert any(want_requested in c for c in first), "first entry ids=%s (expected %s)" % (first, want_requested)
    assert any(want_resolved in c for c in second), "second entry ids=%s (expected %s)" % (second, want_resolved)
    seqs = [eseq(e) for e in entries]
    if all(seq is not None for seq in seqs):
        assert seqs[0] < seqs[1], "sequence not increasing: %s" % seqs
    return "ids=%s seq=%s order=requested->resolved" % ("|".join(first) + " , " + "|".join(second), seqs)


def check_summary_carries_tool_name():
    requested, resolved = durable_pair("apr-50")
    entries = build([requested, resolved])
    summaries = []
    for entry in entries:
        summary = esummary(entry)
        assert TOOL_NAME in summary, "summary %r lacks tool name %r" % (summary, TOOL_NAME)
        summaries.append(summary)
    return "summaries carry tool name %r: %s" % (TOOL_NAME, summaries)


def check_json_path():
    requested, resolved = durable_pair("apr-10", "applied", "allow_once")
    entries = build([requested, resolved])
    parsed, api = json_view(entries)
    rows = _rows(parsed)
    kinds = [row_field(row, "kind", "type") for row in rows]
    statuses = [row_field(row, "status", "state", "phase") for row in rows]
    ids = [row_field(row, "canonical_event_id", "canonical_id", "id", "entry_id", "event_id") for row in rows]
    assert kinds == ["approval", "approval"], "json kinds=%s (expected two 'approval' rows)" % kinds
    assert statuses == ["pending", "applied"], "json statuses=%s (expected pending, applied)" % statuses
    assert ids == [canonical_id("apr-10", "requested"), canonical_id("apr-10", "resolved")], "json ids=%s" % ids
    return "api=%s json kinds=%s statuses=%s ids=%s" % (api, kinds, statuses, ids)


def check_rendered_text_path():
    requested, resolved = durable_pair("apr-10", "applied", "allow_once")
    entries = build([requested, resolved])
    text, api = render_text(entries)
    assert "approval" in text.lower(), "rendered text has no approval row: %r" % text[:200]
    assert TOOL_NAME in text, "rendered text lacks tool name %r" % TOOL_NAME
    return "renderer=%s rendered approval rows with tool name (chars=%d)" % (api, len(text))


def check_text_carries_labels():
    for index, (outcome, decision) in enumerate(OUTCOMES):
        approval_id = "apr-6%d" % index
        requested, resolved = durable_pair(approval_id, outcome, decision, base=60 + index * 2)
        entries = build([requested, resolved])
        text, _api = render_text(entries)
        for label in ("pending", outcome):
            variants = TEXT_VARIANTS.get(label, (label,))
            assert any(variant.lower() in text.lower() for variant in variants), (
                "label %r absent from rendered text: %r" % (label, text[:200])
            )
    return "rendered text carries approval labels for requested + %d outcomes" % len(OUTCOMES)


def check_no_raw_leak():
    requested, resolved = durable_pair("apr-70")
    entries = build([requested, resolved])
    text, text_api = render_text(entries)
    assert CONSENT_SENTINEL not in text, "consent preview leaked into rendered text"
    assert ARGS_SENTINEL not in text, "raw arguments leaked into rendered text"
    parsed, json_api = json_view(entries)
    blob = json.dumps(parsed, default=str)
    assert CONSENT_SENTINEL not in blob, "consent preview leaked into JSON output"
    assert ARGS_SENTINEL not in blob, "raw arguments leaked into JSON output"
    return "no consent preview / raw arguments in text (%s) or json (%s)" % (text_api, json_api)


def check_legacy_neighbour():
    legacy = make_event(
        90,
        "policy_confirmation_prompt",
        {"tool_name": TOOL_NAME, "command": TOOL_NAME, "reason": "policy requires approval"},
        "2026-03-22T10:00:01+00:00",
    )
    requested, resolved = durable_pair("apr-80")
    entries = build([legacy, requested, resolved])
    durable_ids = {canonical_id("apr-80", "requested"), canonical_id("apr-80", "resolved")}
    legacy_entries = [
        entry
        for entry in entries
        if ekind(entry) == "approval" and not (set(id_candidates(entry)) & durable_ids)
    ]
    assert legacy_entries, "legacy policy_confirmation_prompt not projected as an approval entry"
    assert estatus(legacy_entries[0]) == "pending", "legacy status=%r (expected 'pending')" % estatus(legacy_entries[0])
    durable_rows = [entry for entry in entries if set(id_candidates(entry)) & durable_ids]
    assert len(durable_rows) == 2, "expected 2 durable approval rows, got %d" % len(durable_rows)
    return "legacy prompt still kind=approval status=pending alongside %d durable row(s)" % len(durable_rows)


def check_unrelated_neighbours():
    switched = make_event(95, "agent.switched", {"from_agent": "a", "to_agent": "cordoctor"}, "2026-03-22T10:00:03+00:00")
    unrelated = make_event(96, "custom.unrelated", {"note": "neighbour"}, "2026-03-22T10:00:04+00:00")
    requested, resolved = durable_pair("apr-90")
    entries = build([switched, unrelated, requested, resolved])
    approvals = [entry for entry in entries if ekind(entry) == "approval"]
    assert len(approvals) == 2, "expected exactly 2 approval entries, got %d" % len(approvals)
    kinds = {}
    for event_type in ("agent.switched", "custom.unrelated"):
        entry = find_by_source(entries, event_type)
        assert entry is not None, "neighbour %s missing from timeline" % event_type
        assert ekind(entry) != "approval", "neighbour %s wrongly projected as approval" % event_type
        kinds[event_type] = ekind(entry)
    return "neighbour kinds: %s (timeline entries=%d)" % (
        ", ".join("%s=%s" % (k, v) for k, v in kinds.items()),
        len(entries),
    )


def check_projected_once():
    requested, resolved = durable_pair("apr-95")
    entries = build([requested, resolved])
    approvals = [entry for entry in entries if ekind(entry) == "approval"]
    assert len(approvals) == 2, "expected 2 approval entries, got %d" % len(approvals)
    for entry in entries:
        summary = esummary(entry)
        assert summary not in ("approval.requested", "approval.resolved"), (
            "durable approval event also emitted as a generic event row: %r" % summary
        )
    return "durable events projected once each as approval rows (entries=%d)" % len(entries)


def check_not_tool_execution():
    requested, resolved = durable_pair("apr-96")
    entries = build([requested, resolved])
    phrases = ("executed", "ran successfully", "reported ok", "tool result", "invocation", "succeeded", "completed")
    for entry in entries:
        assert ekind(entry) != "tool", "approval event projected as a tool entry (kind=tool)"
        summary = esummary(entry).lower()
        for phrase in phrases:
            assert phrase not in summary, "approval summary %r implies tool execution (%r)" % (summary, phrase)
    return "approval rows are kind=approval only, no tool-execution wording (kinds=%s)" % [
        ekind(entry) for entry in entries
    ]


def main():
    run("c1", "The installed openminion artifact is identified by version and location.", check_installed_artifact)
    run(
        "c2",
        "A durable approval.requested event is projected as an approval timeline entry with status pending.",
        check_requested_pending,
        bug_specific=True,
    )
    run(
        "c3",
        "A durable approval.resolved event with outcome applied is projected as an approval entry with status applied and its tool name.",
        check_resolved_applied,
        bug_specific=True,
    )
    run(
        "c4",
        "Durable approval.resolved events carry the applied, denied, expired and cancelled status labels.",
        check_outcome_labels,
        bug_specific=True,
    )
    run(
        "c5",
        "Durable approval entries are attributed to the policy actor.",
        check_actor_policy,
        bug_specific=True,
    )
    run(
        "c6",
        "Durable approval entries keep their canonical approval ids and requested-before-resolved ordering.",
        check_canonical_ids_and_order,
        bug_specific=True,
    )
    run(
        "c7",
        "Durable approval entry summaries carry the bounded tool name.",
        check_summary_carries_tool_name,
        bug_specific=True,
    )
    run(
        "c8",
        "The timeline JSON path projects the durable approval events as approval rows with pending/applied statuses and canonical ids.",
        check_json_path,
        bug_specific=True,
    )
    run(
        "c9",
        "The rendered timeline text path projects the durable approval events as approval rows.",
        check_rendered_text_path,
        bug_specific=True,
    )
    run(
        "c10",
        "The rendered timeline text carries the pending and applied/denied/expired/cancelled approval labels.",
        check_text_carries_labels,
        bug_specific=True,
    )
    run(
        "c11",
        "No raw consent preview or raw tool arguments leak into the timeline text or JSON output.",
        check_no_raw_leak,
    )
    run(
        "c12",
        "The legacy policy_confirmation_prompt neighbour is still projected as a pending approval entry next to durable approval rows.",
        check_legacy_neighbour,
    )
    run(
        "c13",
        "Unrelated-event neighbours are not swept into the approval projection.",
        check_unrelated_neighbours,
    )
    run(
        "c14",
        "Each durable approval event is projected exactly once as an approval entry and not duplicated as a generic event.",
        check_projected_once,
    )
    run(
        "c15",
        "Approval facts are not presented as proof of tool execution.",
        check_not_tool_execution,
    )
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
