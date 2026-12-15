#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #1029 (published 0.1.25 -> 0.1.26).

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
TOOL = "file.write"
CONSENT = "SYNTHETIC-CONSENT-PREVIEW-SECRET"
ARGS = "SYNTHETIC-RAW-ARGUMENTS-SECRET"
OUTCOMES = (("applied", "allow_once"), ("denied", "deny"), ("expired", None), ("cancelled", None))
LABEL_WORDS = {
    "pending": ("pending",),
    "applied": ("applied", "apply"),
    "denied": ("denied", "deny"),
    "expired": ("expired", "expire"),
    "cancelled": ("cancelled", "canceled", "cancel"),
}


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
    except Exception as exc:
        emit(cid, claim, False, "%s: %s" % (type(exc).__name__, exc), bug_specific, scope)
    else:
        emit(cid, claim, True, observed, bug_specific, scope)


# --------------------------------------------------------------- entry access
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


def ids_of(e):
    vals = []
    for name in ("canonical_event_id", "canonical_id", "logical_id", "id", "entry_id", "event_id", "key"):
        value = _get(e, name, default=None)
        if value in (None, ""):
            continue
        text = str(value)
        if text not in vals:
            vals.append(text)
    return vals


def seq_of(e):
    for name in ("seq", "index", "position", "order", "ordinal", "n"):
        value = _get(e, name, default=None)
        if isinstance(value, int):
            return value
    return None


# ------------------------------------------------------------ event factories
def canon_id(approval_id, phase):
    try:
        from openminion.modules.session.approval import approval_canonical_event_id

        return approval_canonical_event_id(approval_id, phase)
    except Exception:
        return "approval:%s:%s" % (approval_id, phase)


def _canonicalise(raw, phase):
    """Use the package's canonical approval payload builder when available."""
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
            merged["arguments"] = ARGS
            return merged
        break
    return raw


def requested_payload(approval_id):
    return _canonicalise(
        {
            "phase": "requested",
            "approval_id": approval_id,
            "session_id": SESSION,
            "trace_id": "trace-" + approval_id,
            "agent_id": "cordoctor",
            "tool_name": TOOL,
            "consent_preview": "Write " + CONSENT + " to the target file",
            "arguments": ARGS,
            "requested_at": "2026-03-22T10:00:02+00:00",
            "expires_at": "2026-03-22T10:05:02+00:00",
        },
        "requested",
    )


def resolved_payload(approval_id, outcome, decision):
    raw = {
        "phase": "resolved",
        "approval_id": approval_id,
        "session_id": SESSION,
        "trace_id": "trace-" + approval_id,
        "agent_id": "cordoctor",
        "tool_name": TOOL,
        "consent_preview": "Write " + CONSENT + " to the target file",
        "arguments": ARGS,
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

        def pick(*cands):
            for cand in cands:
                if cand in names:
                    return cand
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
        canon_id(approval_id, "requested"),
    )
    resolved = make_event(
        base + 1,
        "approval.resolved",
        resolved_payload(approval_id, outcome, decision),
        "2026-03-22T10:00:07+00:00",
        canon_id(approval_id, "resolved"),
    )
    return requested, resolved


# ------------------------------------------------------------ timeline access
def build(events):
    events = list(events)
    try:
        return list(st.build_timeline(events=events))
    except TypeError:
        return list(st.build_timeline(events=events, session_id=SESSION))


def find_canonical(entries, approval_id, phase):
    want = canon_id(approval_id, phase)
    for entry in entries:
        if any(want in c for c in ids_of(entry)):
            return entry
    return None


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
        if isinstance(row, dict):
            if any(key in row for key in ("kind", "type", "status", "state", "phase", "actor")):
                return True
        elif _get(row, "kind", default=None):
            return True
    return False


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


def _callables(tokens, extra=()):
    names = []
    for name in dir(st):
        if name.startswith("__"):
            continue
        obj = getattr(st, name, None)
        if not callable(obj):
            continue
        low = name.lower()
        if any(tok in low for tok in tokens) or name in extra:
            names.append(name)
    return names


def render_text(entries):
    """Exercise the package's timeline text renderer."""
    names = _callables(("render", "format", "text", "print", "display", "show"))
    names.sort(key=lambda n: (0 if "render" in n.lower() else 1, n))
    errors = []
    fallback = None
    for name in names:
        fn = getattr(st, name)
        for kwargs in ({}, {"session_id": SESSION}, {"limit": 200}):
            try:
                out = fn(entries, **kwargs)
            except TypeError as exc:
                errors.append("%s:%s" % (name, exc))
                continue
            except Exception as exc:
                errors.append("%s:%s" % (name, type(exc).__name__))
                continue
            if isinstance(out, str) and out.strip():
                if _parse_jsonish(out) is None:
                    return out, name
                fallback = fallback or (out, name)
            elif out is not None and not isinstance(out, str):
                fallback = fallback or (str(out), name)
    if fallback:
        return fallback
    raise RuntimeError("no text renderer (%s)" % ("; ".join(errors)[:150] or "none"))


def json_view(entries):
    """Exercise the package's own JSON projection of the timeline."""
    names = _callables(("json", "dict", "payload", "serial", "export", "dump"))
    names.sort(key=lambda n: (0 if "json" in n.lower() else 1, n))
    errors = []
    for name in names:
        fn = getattr(st, name)
        for call in (
            lambda fn=fn: fn(entries),
            lambda fn=fn: fn(entries=entries),
            lambda fn=fn: fn(timeline=entries),
            lambda fn=fn: fn(events=entries),
            lambda fn=fn: fn(rows=entries),
        ):
            try:
                out = call()
            except TypeError as exc:
                errors.append("%s:%s" % (name, exc))
                continue
            except Exception as exc:
                errors.append("%s:%s" % (name, type(exc).__name__))
                continue
            parsed = _parse_jsonish(out)
            if parsed is not None and _has_kind(parsed):
                return parsed, name
    renderer = getattr(st, "render_timeline", None)
    if callable(renderer):
        for kw in (
            {"fmt": "json"},
            {"format": "json"},
            {"as_json": True},
            {"json": True},
            {"output": "json"},
            {"mode": "json"},
        ):
            try:
                out = renderer(entries, **kw)
            except Exception:
                continue
            parsed = _parse_jsonish(out)
            if parsed is not None and _has_kind(parsed):
                return parsed, "render_timeline(%s)" % list(kw)[0]
    for method in ("to_dict", "as_dict", "to_json", "as_json"):
        rows = []
        ok = True
        for entry in entries:
            fn = getattr(entry, method, None)
            if not callable(fn):
                ok = False
                break
            try:
                value = fn()
            except Exception:
                ok = False
                break
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except Exception:
                    ok = False
                    break
            rows.append(value)
        if ok and rows and _has_kind(rows):
            return rows, "entry.%s()" % method
    raise RuntimeError("no JSON projection (%s)" % ("; ".join(errors)[:150] or "none"))


# --------------------------------------------------------------------- checks
def check_artifact():
    version = importlib.metadata.version("openminion")
    return "openminion==%s at %s" % (version, st.__file__.rsplit("openminion", 1)[0] + "openminion")


def check_core_projection():
    requested, resolved = durable_pair("apr-10")
    entries = build([requested, resolved])
    assert len(entries) == 2, "entries=%d" % len(entries)
    kinds = [ekind(e) for e in entries]
    assert kinds == ["approval", "approval"], "kind=%s" % kinds
    actors = [eactor(e) for e in entries]
    assert actors == ["policy", "policy"], "actor=%s" % actors
    statuses = [estatus(e) for e in entries]
    assert statuses == ["pending", "applied"], "status=%s" % statuses
    for entry in entries:
        assert TOOL in esummary(entry), "summary %r" % esummary(entry)
        assert esummary(entry) not in ("approval.requested", "approval.resolved"), "generic summary"
    return "kind=approval x2, actor=policy, status=pending/applied, tool=%s" % TOOL


def check_outcome_labels():
    seen = []
    for index, (outcome, decision) in enumerate(OUTCOMES):
        approval_id = "apr-2%d" % index
        requested, resolved = durable_pair(approval_id, outcome, decision, base=20 + index * 2)
        entries = build([requested, resolved])
        entry = find_canonical(entries, approval_id, "resolved")
        assert entry is not None, "%s: no row" % outcome
        assert ekind(entry) == "approval", "%s: kind=%s" % (outcome, ekind(entry))
        assert estatus(entry) == outcome, "%s: status=%s" % (outcome, estatus(entry))
        seen.append(outcome)
    return "labels applied/denied/expired/cancelled -> %s" % ",".join(seen)


def check_canonical_ids_order():
    requested, resolved = durable_pair("apr-40")
    entries = build([requested, resolved])
    assert len(entries) == 2, "entries=%d" % len(entries)
    assert [ekind(e) for e in entries] == ["approval", "approval"], "kind"
    want_req = canon_id("apr-40", "requested")
    want_res = canon_id("apr-40", "resolved")
    first, second = ids_of(entries[0]), ids_of(entries[1])
    assert any(want_req in c for c in first), "first ids=%s" % first
    assert any(want_res in c for c in second), "second ids=%s" % second
    seqs = [seq_of(e) for e in entries]
    if all(s is not None for s in seqs):
        assert seqs[0] < seqs[1], "seq=%s" % seqs
    return "ids %s,%s seq=%s" % (want_req, want_res, seqs)


def check_json_path():
    requested, resolved = durable_pair("apr-10", "applied", "allow_once")
    entries = build([requested, resolved])
    parsed, api = json_view(entries)
    rows = _rows(parsed)
    kinds = [row_field(r, "kind", "type") for r in rows]
    statuses = [row_field(r, "status", "state", "phase") for r in rows]
    ids = [row_field(r, "canonical_event_id", "canonical_id", "id", "entry_id", "event_id") for r in rows]
    assert kinds == ["approval", "approval"], "json kind=%s" % kinds
    assert statuses == ["pending", "applied"], "json status=%s" % statuses
    assert ids == [canon_id("apr-10", "requested"), canon_id("apr-10", "resolved")], "json ids=%s" % ids
    return "json(%s) kind=approval x2 status=pending/applied ids ok" % api


def check_text_path():
    requested, resolved = durable_pair("apr-10", "applied", "allow_once")
    entries = build([requested, resolved])
    text, api = render_text(entries)
    low = text.lower()
    assert TOOL in text, "text lacks tool name"
    assert "approval" in low, "text lacks approval row"
    for label in ("pending", "applied"):
        assert any(w in low for w in LABEL_WORDS[label]), "text lacks %s" % label
    assert "approval.requested" not in low, "text shows raw event type"
    return "text(%s) approval rows, tool=%s, labels pending/applied" % (api, TOOL)


def check_no_raw_leak():
    requested, resolved = durable_pair("apr-70")
    entries = build([requested, resolved])
    text, text_api = render_text(entries)
    assert CONSENT not in text, "consent preview in text"
    assert ARGS not in text, "raw arguments in text"
    parsed, json_api = json_view(entries)
    blob = json.dumps(parsed, default=str)
    assert CONSENT not in blob, "consent preview in json"
    assert ARGS not in blob, "raw arguments in json"
    return "no consent/args in text(%s) or json(%s)" % (text_api, json_api)


def check_legacy_neighbour():
    legacy = make_event(
        90,
        "policy_confirmation_prompt",
        {"tool_name": TOOL, "command": TOOL, "reason": "policy requires approval"},
        "2026-03-22T10:00:01+00:00",
    )
    requested, resolved = durable_pair("apr-80")
    entries = build([legacy, requested, resolved])
    assert len(entries) >= 3, "entries=%d" % len(entries)
    legacy_rows = [
        e
        for e in entries
        if ekind(e) == "approval" and "apr-80" not in " ".join(ids_of(e)) and "apr-80" not in esummary(e)
    ]
    assert legacy_rows, "legacy prompt not projected as approval"
    assert estatus(legacy_rows[0]) == "pending", "legacy status=%s" % estatus(legacy_rows[0])
    durable_rows = [e for e in entries if "approval" in esummary(e).lower()]
    assert len(durable_rows) >= 2, "durable rows=%d" % len(durable_rows)
    return "legacy=approval/pending kept beside %d durable row(s)" % len(durable_rows)


def check_unrelated_neighbours():
    switched = make_event(95, "agent.switched", {"from_agent": "a", "to_agent": "cordoctor"}, "2026-03-22T10:00:03+00:00")
    unrelated = make_event(96, "custom.unrelated", {"note": "neighbour"}, "2026-03-22T10:00:04+00:00")
    requested, resolved = durable_pair("apr-90")
    with_nb = build([switched, unrelated, requested, resolved])
    base = build([requested, resolved])
    assert len(with_nb) == len(base) + 2, "entries=%d base=%d" % (len(with_nb), len(base))
    approvals = [e for e in with_nb if ekind(e) == "approval"]
    base_approvals = [e for e in base if ekind(e) == "approval"]
    assert len(approvals) == len(base_approvals), "approval rows=%d base=%d" % (len(approvals), len(base_approvals))
    for entry in approvals:
        blob = (esummary(entry) + " " + " ".join(ids_of(entry))).lower()
        assert "agent.switched" not in blob, "neighbour swept into approval"
        assert "custom.unrelated" not in blob, "neighbour swept into approval"
    return "neighbours kept out of approval rows (entries=%d)" % len(with_nb)


def check_not_tool_execution():
    requested, resolved = durable_pair("apr-96")
    entries = build([requested, resolved])
    phrases = ("executed", "ran successfully", "reported ok", "tool result", "invocation", "succeeded", "completed")
    for entry in entries:
        assert ekind(entry) != "tool", "kind=tool"
        summary = esummary(entry).lower()
        for phrase in phrases:
            assert phrase not in summary, "summary %r" % summary
    return "kind=%s, no tool-execution wording" % ",".join(ekind(e) for e in entries)


def main():
    run("c1", "The installed openminion artifact is identified by version and location.", check_artifact)
    run(
        "c2",
        "Durable approval.requested / approval.resolved events are projected as approval entries (actor policy, pending/applied status, tool name).",
        check_core_projection,
        bug_specific=True,
    )
    run(
        "c3",
        "Durable approval.resolved events carry the applied, denied, expired and cancelled status labels.",
        check_outcome_labels,
        bug_specific=True,
    )
    run(
        "c4",
        "Durable approval entries keep their canonical approval ids and requested-before-resolved ordering.",
        check_canonical_ids_order,
        bug_specific=True,
    )
    run(
        "c5",
        "The timeline JSON path projects the durable approval events as approval rows with pending/applied statuses and canonical ids.",
        check_json_path,
        bug_specific=True,
    )
    run(
        "c6",
        "The rendered timeline text path projects the durable approval events as approval rows with pending/applied labels and the tool name.",
        check_text_path,
        bug_specific=True,
    )
    run(
        "c7",
        "No raw consent preview or raw tool arguments leak into the timeline text or JSON output.",
        check_no_raw_leak,
    )
    run(
        "c8",
        "The legacy policy_confirmation_prompt neighbour is still projected as a pending approval entry next to durable approval rows.",
        check_legacy_neighbour,
    )
    run(
        "c9",
        "Unrelated-event neighbours are not swept into the approval projection.",
        check_unrelated_neighbours,
    )
    run(
        "c10",
        "Approval facts are not presented as proof of tool execution.",
        check_not_tool_execution,
    )
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
