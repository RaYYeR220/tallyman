#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #1029.

Verifies that the *published* openminion package projects durable
``approval.requested`` / ``approval.resolved`` session events as approval
entries in the session timeline (text path and JSON path), with the
pending/applied/denied/expired/cancelled labels, canonical ids and ordering,
legacy and unrelated-event neighbours intact, and no raw consent preview or
raw tool arguments leaking into the output.
"""
from __future__ import annotations

import dataclasses
import importlib.metadata
import json
import re

from openminion.cli.presentation import session_timeline as st
from openminion.modules.storage.runtime.session_store import EventRecord

SESSION = "sess-1"
CONSENT_SENTINEL = "SYNTHETIC-CONSENT-PREVIEW-SECRET"
ARGS_SENTINEL = "SYNTHETIC-RAW-ARGUMENTS-SECRET"
TOOL_NAME = "file.write"
OUTCOMES = (("applied", "allow_once"), ("denied", "deny"), ("expired", None), ("cancelled", None))


def emit(cid, claim, passed, observed, bug_specific, scope="here"):
    record = {
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(record, ensure_ascii=False), flush=True)


def run(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        observed = fn()
        emit(cid, claim, True, observed, bug_specific, scope)
    except Exception as exc:  # probe contract: record the failure and continue
        emit(cid, claim, False, "%s: %s" % (type(exc).__name__, exc), bug_specific, scope)


# ---------------------------------------------------------------- event factory
def canonical_id(approval_id, phase):
    try:
        from openminion.modules.session.approval import approval_canonical_event_id

        return approval_canonical_event_id(approval_id, phase)
    except Exception:
        return "approval:%s:%s" % (approval_id, phase)


def canonical_payload(phase, approval_id="apr-10", outcome=None, decision=None):
    """Build a bounded, canonical approval event payload."""
    raw = {
        "phase": phase,
        "approval_id": approval_id,
        "session_id": SESSION,
        "trace_id": "trace-" + approval_id,
        "agent_id": "cordoctor",
        "tool_name": TOOL_NAME,
        "consent_preview": "Write " + CONSENT_SENTINEL + " to the target file",
        "arguments": ARGS_SENTINEL,
    }
    if phase == "requested":
        raw["requested_at"] = "2026-03-22T10:00:02+00:00"
        raw["expires_at"] = "2026-03-22T10:05:02+00:00"
    else:
        raw["resolved_at"] = "2026-03-22T10:00:07+00:00"
        raw["outcome"] = outcome
        raw["approval_outcome"] = outcome
        if decision is not None:
            raw["decision"] = decision
            raw["approval_decision"] = decision
    try:
        from openminion.modules.session.approval import build_approval_event_payload

        built = build_approval_event_payload(
            phase=phase, payload=raw, session_id=SESSION, agent_id="cordoctor"
        )
    except Exception:
        return raw
    if not isinstance(built, dict):
        return raw
    merged = dict(built)
    merged["consent_preview"] = raw["consent_preview"]
    merged["arguments"] = ARGS_SENTINEL
    return merged


def make_event(idx, event_type, payload, created_at, canonical_event_id=None):
    kwargs = dict(
        id=idx,
        session_id=SESSION,
        event_type=event_type,
        payload=payload,
        created_at=created_at,
        canonical_event_id=canonical_event_id,
    )
    try:
        return EventRecord(**kwargs)
    except TypeError:
        fields = dataclasses.fields(EventRecord)
        names = [f.name for f in fields]

        def pick(*cands):
            for c in cands:
                if c in names:
                    return c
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
        for f in fields:
            if (
                f.name not in data
                and f.default is dataclasses.MISSING
                and f.default_factory is dataclasses.MISSING
            ):
                data[f.name] = None
        return EventRecord(**data)


def requested_event(idx, approval_id="apr-10", created_at="2026-03-22T10:00:02+00:00"):
    return make_event(
        idx,
        "approval.requested",
        canonical_payload("requested", approval_id=approval_id),
        created_at,
        canonical_id(approval_id, "requested"),
    )


def resolved_event(idx, approval_id="apr-10", outcome="applied", decision="allow_once",
                   created_at="2026-03-22T10:00:07+00:00"):
    return make_event(
        idx,
        "approval.resolved",
        canonical_payload("resolved", approval_id=approval_id, outcome=outcome, decision=decision),
        created_at,
        canonical_id(approval_id, "resolved"),
    )


def timeline(events):
    return st.build_timeline(events=events)


def text_of(entries):
    return st.render_timeline(session_id=SESSION, entries=entries)


def json_of(entries):
    payload = st.timeline_payload(session_id=SESSION, entries=entries)
    json.dumps(payload)
    return payload


def kinds_in(text):
    kinds = []
    for line in text.splitlines():
        parts = [p.strip() for p in re.split(r"\s{2,}", line) if p.strip()]
        if len(parts) >= 3 and parts[1] in ("tool", "approval", "handoff", "message", "event"):
            kinds.append(parts[1])
    return kinds


# ---------------------------------------------------------------------- checks
def c1_version():
    try:
        version = importlib.metadata.version("openminion")
    except Exception:
        version = getattr(st, "__version__", "unknown")
    assert version and version != "unknown", "cannot determine installed openminion version"
    return "installed artifact openminion==%s" % version


def c2_requested_kind_status():
    entries = timeline([requested_event(10)])
    assert len(entries) == 1, "expected 1 entry, got %d" % len(entries)
    e = entries[0]
    assert e.kind == "approval", "kind=%r (expected 'approval')" % e.kind
    assert e.status == "pending", "status=%r (expected 'pending')" % e.status
    assert e.event_type == "approval.requested", "event_type=%r" % e.event_type
    return "kind=%s status=%s summary=%r" % (e.kind, e.status, e.summary)


def c3_resolved_kind_status():
    entries = timeline([resolved_event(11, outcome="applied", decision="allow_once")])
    assert len(entries) == 1, "expected 1 entry, got %d" % len(entries)
    e = entries[0]
    assert e.kind == "approval", "kind=%r (expected 'approval')" % e.kind
    assert e.status == "applied", "status=%r (expected 'applied')" % e.status
    assert e.event_type == "approval.resolved", "event_type=%r" % e.event_type
    return "kind=%s status=%s summary=%r" % (e.kind, e.status, e.summary)


def c4_outcome_labels():
    observed = []
    for idx, (outcome, decision) in enumerate(OUTCOMES):
        entries = timeline([resolved_event(20 + idx, outcome=outcome, decision=decision)])
        assert len(entries) == 1, "%s: expected 1 entry, got %d" % (outcome, len(entries))
        e = entries[0]
        assert e.kind == "approval", "%s: kind=%r (expected 'approval')" % (outcome, e.kind)
        assert e.status == outcome, "%s: status=%r (expected %r)" % (outcome, e.status, outcome)
        observed.append("%s->%s" % (outcome, e.status))
    return "status labels: " + ", ".join(observed)


def c5_actor_policy():
    entries = timeline([requested_event(30), resolved_event(31)])
    actors = [e.actor for e in entries]
    for e in entries:
        assert e.actor == "policy", "event_type=%s actor=%r (expected 'policy')" % (
            e.event_type, e.actor,
        )
    return "actor=%s for %d approval entries" % (actors[0], len(entries))


def c6_canonical_ids_ordering():
    entries = timeline([
        requested_event(40, approval_id="apr-40", created_at="2026-03-22T10:00:02+00:00"),
        resolved_event(41, approval_id="apr-40", created_at="2026-03-22T10:00:07+00:00"),
    ])
    assert len(entries) == 2, "expected 2 entries, got %d" % len(entries)
    first, second = entries
    assert first.event_type == "approval.requested", "first event_type=%r" % first.event_type
    assert second.event_type == "approval.resolved", "second event_type=%r" % second.event_type
    assert first.event_id == "approval:apr-40:requested", "first event_id=%r" % first.event_id
    assert second.event_id == "approval:apr-40:resolved", "second event_id=%r" % second.event_id
    assert first.seq < second.seq, "seq not increasing: %r then %r" % (first.seq, second.seq)
    return "ids=%s,%s seq=%s,%s" % (first.event_id, second.event_id, first.seq, second.seq)


def c7_tool_name_in_summary():
    entries = timeline([requested_event(50), resolved_event(51)])
    for e in entries:
        assert TOOL_NAME in e.summary, "%s: summary %r lacks tool name %r" % (
            e.event_type, e.summary, TOOL_NAME,
        )
    return "summaries carry tool name %r: %r" % (TOOL_NAME, [e.summary for e in entries])


def c8_json_path():
    entries = timeline([requested_event(60), resolved_event(61, outcome="applied")])
    payload = json_of(entries)
    items = payload.get("entries")
    assert isinstance(items, list) and len(items) == 2, "json entries=%r" % (items,)
    first, second = items
    assert first.get("kind") == "approval", "json kind=%r" % first.get("kind")
    assert second.get("kind") == "approval", "json kind=%r" % second.get("kind")
    assert first.get("status") == "pending", "json status=%r" % first.get("status")
    assert second.get("status") == "applied", "json status=%r" % second.get("status")
    assert first.get("event_id") == "approval:apr-10:requested", "json event_id=%r" % first.get(
        "event_id"
    )
    assert second.get("event_id") == "approval:apr-10:resolved", "json event_id=%r" % second.get(
        "event_id"
    )
    return "json kinds=%s,%s statuses=%s,%s ids=%s,%s" % (
        first.get("kind"), second.get("kind"), first.get("status"), second.get("status"),
        first.get("event_id"), second.get("event_id"),
    )


def c9_text_path_kind_and_tool():
    entries = timeline([requested_event(70), resolved_event(71, outcome="applied")])
    text = text_of(entries)
    kinds = kinds_in(text)
    assert kinds.count("approval") == 2, "rendered kinds=%r" % (kinds,)
    assert TOOL_NAME in text, "rendered text lacks tool name %r" % TOOL_NAME
    return "rendered kinds=%r tool name present" % (kinds,)


def c10_text_path_labels():
    events = [requested_event(80)]
    for idx, (outcome, decision) in enumerate(OUTCOMES):
        events.append(resolved_event(81 + idx, outcome=outcome, decision=decision))
    text = text_of(timeline(events))
    lowered = text.lower()
    assert "pending" in lowered or "requested" in lowered, "requested label absent from text"
    for outcome, decision in OUTCOMES:
        labels = [outcome]
        if decision:
            labels.append(decision)
        assert any(label in lowered for label in labels), "outcome label %r absent from text" % outcome
    return "text carries approval labels for requested + %d outcomes" % len(OUTCOMES)


def c11_no_raw_consent_or_arguments():
    entries = timeline([requested_event(90), resolved_event(91, outcome="applied")])
    text = text_of(entries)
    blob = text + "\n" + json.dumps(json_of(entries))
    assert CONSENT_SENTINEL not in blob, "consent preview leaked into timeline output"
    assert ARGS_SENTINEL not in blob, "raw arguments leaked into timeline output"
    return "no consent preview / raw arguments in text or json output"


def c12_legacy_neighbour():
    legacy = make_event(
        100,
        "policy_confirmation_prompt",
        {"body": "confirm write?"},
        "2026-03-22T10:00:01+00:00",
        "legacy-1",
    )
    entries = timeline([legacy, requested_event(101)])
    legacy_entries = [e for e in entries if e.event_type == "policy_confirmation_prompt"]
    assert len(legacy_entries) == 1, "legacy prompt rows=%d" % len(legacy_entries)
    e = legacy_entries[0]
    assert e.kind == "approval", "legacy kind=%r (expected 'approval')" % e.kind
    assert e.status == "pending", "legacy status=%r (expected 'pending')" % e.status
    return "legacy prompt still kind=approval status=pending alongside %d durable row(s)" % (
        len(entries) - 1,
    )


def c13_unrelated_neighbours():
    switched = make_event(
        110, "agent.switched", {"from_agent_id": "a", "to_agent_id": "b", "reason": "handoff"},
        "2026-03-22T10:00:03+00:00", "switch-1",
    )
    other = make_event(111, "custom.unrelated", {"note": "n"}, "2026-03-22T10:00:04+00:00", "other-1")
    entries = timeline([switched, other, requested_event(112)])
    by_type = {e.event_type: e for e in entries}
    assert "agent.switched" in by_type, "agent.switched neighbour dropped"
    assert by_type["agent.switched"].kind != "approval", "agent.switched mislabelled as approval"
    assert "custom.unrelated" in by_type, "unrelated event dropped"
    assert by_type["custom.unrelated"].kind != "approval", "unrelated event mislabelled as approval"
    return "neighbour kinds: agent.switched=%s custom.unrelated=%s" % (
        by_type["agent.switched"].kind, by_type["custom.unrelated"].kind,
    )


def c14_omitted_progress_events():
    queued = make_event(120, "run.queued", {}, "2026-03-22T10:00:05+00:00", "q-1")
    entries = timeline([queued, requested_event(121)])
    types = [e.event_type for e in entries]
    assert "run.queued" not in types, "progress event run.queued was not omitted: %r" % (types,)
    return "event types in timeline: %r" % (types,)


def c15_not_tool_execution():
    entries = timeline([requested_event(130), resolved_event(131, outcome="applied")])
    tool_rows = [e for e in entries if e.kind == "tool"]
    assert not tool_rows, "approval facts produced %d tool rows" % len(tool_rows)
    text = text_of(entries).lower()
    for word in ("executed", "execution", "succeeded", "completed", "performed", "invoked"):
        assert word not in text, "approval row claims tool execution (%r)" % word
    return "approval rows are kind=approval only, no tool-execution wording"


def main():
    run("c1", "The probe identifies the installed published openminion artifact/version.",
        c1_version, bug_specific=False)
    run("c2", "A durable approval.requested event is projected as a kind='approval' entry with status='pending'.",
        c2_requested_kind_status, bug_specific=True)
    run("c3", "A durable approval.resolved event with outcome 'applied' is projected as a kind='approval' entry with status='applied'.",
        c3_resolved_kind_status, bug_specific=True)
    run("c4", "Each resolved approval outcome (applied, denied, expired, cancelled) is projected as a kind='approval' entry whose status is that outcome label.",
        c4_outcome_labels, bug_specific=True)
    run("c5", "Durable approval entries are attributed to the 'policy' actor rather than an empty actor.",
        c5_actor_policy, bug_specific=True)
    run("c6", "Approval timeline entries carry the canonical event id approval:<id>:<phase> and the requested entry is ordered before the resolved entry with increasing seq.",
        c6_canonical_ids_ordering, bug_specific=True)
    run("c7", "The projected approval entry summary surfaces the bounded tool name from the validated approval payload.",
        c7_tool_name_in_summary, bug_specific=True)
    run("c8", "The JSON timeline path exposes the approval entries with kind='approval', the pending/applied status labels and canonical event ids.",
        c8_json_path, bug_specific=True)
    run("c9", "The rendered timeline text shows the durable approval rows with kind 'approval' and the bounded tool name.",
        c9_text_path_kind_and_tool, bug_specific=True)
    run("c10", "The rendered timeline text discloses the approval disposition labels (pending/applied/denied/expired/cancelled) for the durable approval rows.",
        c10_text_path_labels, bug_specific=True)
    run("c11", "Neither the rendered timeline text nor the JSON timeline payload contains the raw consent preview or the raw tool arguments.",
        c11_no_raw_consent_or_arguments, bug_specific=False)
    run("c12", "A legacy policy_confirmation_prompt neighbour is still projected as its own kind='approval' entry with status='pending'.",
        c12_legacy_neighbour, bug_specific=False)
    run("c13", "Unrelated-event neighbours are still projected with their own kind and are not mislabelled as approvals.",
        c13_unrelated_neighbours, bug_specific=False)
    run("c14", "Progress-only event types such as run.queued stay omitted from the timeline.",
        c14_omitted_progress_events, bug_specific=False)
    run("c15", "Approval facts are never presented as proof of tool execution (no kind='tool' rows, no tool-execution wording).",
        c15_not_tool_execution, bug_specific=False)
    print("DONE")


if __name__ == "__main__":
    main()
