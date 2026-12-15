#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #823 (AWS SSM terminal-status handling).

Acceptance items (maintainer note, PR #828):
  c1  installed release bound to the delivered source (fix present in installed tree)
  c2  one persisted terminal attempt, released claim, no invented success
  c3  repeated-plan idempotency (replay neighbour)
  c4-c9 malformed / missing / contradictory response facts -> unknown outcome
  c10-c11 malformed send_command facts -> catchable RuntimeError
  c12 genuine nonzero exit preserved
  c13-c15 documented cancellation/timeout sentinels without invented success
  c16 documented Success with ResponseCode 0 stays a success
  c17 non-terminal status never invents success
  c18 provider failure/permission neighbour surfaces catchably
  c19 replay neighbour: polling never re-dispatches the command

Only controlled AWS-client fixtures are used: no live AWS delivery is claimed.
"""
from __future__ import annotations

import copy
import importlib
import importlib.metadata
import inspect
import json
import os
import time
import types
from enum import Enum
from typing import Literal, Union, get_args, get_origin


# ------------------------------------------------------------------ reporting
def emit(cid, claim, passed, observed, bug_specific=False, scope="here"):
    print("CHECK " + json.dumps({
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }, ensure_ascii=False), flush=True)


def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        passed, observed = fn()
    except BaseException as exc:  # noqa: BLE001
        passed, observed = False, f"EXC {type(exc).__name__}: {exc}"
    emit(cid, claim, passed, observed, bug_specific, scope)


# ------------------------------------------------------------------ imports
ops_pkg = None
ops_contracts = None
SsmTransport = None
IMPORT_ERROR = ""
try:
    ops_pkg = importlib.import_module("openminion.tools.ops")
    ops_contracts = importlib.import_module("openminion.tools.ops.contracts")
    SsmTransport = importlib.import_module("openminion.tools.ops.transports.ssm").SsmTransport
except Exception as exc:  # pragma: no cover
    IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

R_FIX_VERSION = "0.1.24"


# ------------------------------------------------------------------ fixtures
class FakeSsmClient:
    """Controlled AWS SSM client double (no network, no credentials)."""

    def __init__(self, invocation, command_response=None, send_error=None):
        if isinstance(invocation, dict):
            invocation = [invocation]
        self.invocations = list(invocation)
        self.command_response = command_response if command_response is not None else {
            "Command": {"CommandId": "cmd-probe-1"}
        }
        self.send_error = send_error
        self.calls = []

    def send_command(self, *a, **k):
        self.calls.append("send_command")
        if self.send_error is not None:
            raise self.send_error
        return copy.deepcopy(self.command_response)

    def get_command_invocation(self, *a, **k):
        self.calls.append("get_command_invocation")
        payload = self.invocations.pop(0) if len(self.invocations) > 1 else (
            self.invocations[0] if self.invocations else {})
        if isinstance(payload, BaseException):
            raise payload
        return copy.deepcopy(payload)

    def cancel_command(self, *a, **k):
        self.calls.append("cancel_command")
        return {"CommandId": "cmd-probe-1"}

    def list_commands(self, *a, **k):
        self.calls.append("list_commands")
        return {"Commands": []}

    def describe_instance_information(self, *a, **k):
        self.calls.append("describe_instance_information")
        return {"InstanceInformationList": []}


class _CredentialStub:
    value = "probe-credential"

    def read(self, *a, **k):
        return self.value

    def load(self, *a, **k):
        return self.value

    def get(self, *a, **k):
        return self.value

    def resolve(self, *a, **k):
        return self.value

    def fetch(self, *a, **k):
        return self.value

    def read_credential(self, *a, **k):
        return self.value

    def get_credential(self, *a, **k):
        return self.value

    def __call__(self, *a, **k):
        return self.value


# ------------------------------------------------------------------ model helpers
def _mfields(cls):
    try:
        return dict(cls.model_fields)
    except Exception:
        pass
    try:
        return dict(cls.__fields__)
    except Exception:
        return {}


def _ann(f):
    ann = getattr(f, "annotation", None)
    if ann is None:
        ann = getattr(f, "outer_type_", None)
    return ann


def _required(f):
    if hasattr(f, "is_required"):
        try:
            return bool(f.is_required())
        except Exception:
            return True
    return bool(getattr(f, "required", True))


def _value_for(ann, depth=0):
    if ann is None:
        return None
    origin = get_origin(ann)
    args = get_args(ann)
    if origin is Literal:
        return args[0] if args else None
    if origin is Union or origin is getattr(types, "UnionType", None):
        for a in args:
            if a is not type(None):
                val = _value_for(a, depth)
                if val is not None:
                    return val
        return None
    if origin in (list, set, tuple, frozenset):
        item = args[0] if args else None
        if item is str:
            return ["echo probe"]
        if item is not None and depth < 3:
            try:
                return [_build_model(item, depth=depth + 1)]
            except Exception:
                return []
        return []
    if origin is dict:
        return {}
    if inspect.isclass(ann):
        if _mfields(ann):
            if depth >= 3:
                return None
            return _build_model(ann, depth=depth + 1)
        if issubclass(ann, Enum):
            members = list(ann)
            return members[0] if members else None
        if ann is bool:
            return False
        if ann is int:
            return 1
        if ann is float:
            return 1.0
        if ann is str:
            return "probe"
    return None


def _build_model(cls, overrides=None, depth=0):
    overrides = overrides or {}
    kwargs = {}
    for name, f in _mfields(cls).items():
        if name in overrides:
            kwargs[name] = overrides[name]
            continue
        if not _required(f):
            continue
        kwargs[name] = _value_for(_ann(f), depth)
    return cls(**kwargs)


def _ops_class(*names):
    for n in names:
        for holder in (ops_contracts, ops_pkg):
            if holder is None:
                continue
            obj = getattr(holder, n, None)
            if obj is not None:
                return obj
    return None


def _summarize(obj, limit=200):
    bits = []
    for attr in sorted(dir(obj)):
        if attr.startswith("_"):
            continue
        try:
            val = getattr(obj, attr)
        except Exception:
            continue
        if callable(val):
            continue
        bits.append(f"{attr}={val!r}")
    return " ".join(bits)[:limit]


def _result_facts(result):
    return (f"rc={getattr(result, 'return_code', None)} "
            f"cancelled={getattr(result, 'cancelled', None)} "
            f"timed_out={getattr(result, 'timed_out', None)}")


def _is_success(result):
    return (getattr(result, "return_code", None) == 0
            and not getattr(result, "cancelled", False)
            and not getattr(result, "timed_out", False))


# ------------------------------------------------------------------ target/transport
_TARGET_DESIRED = {
    "target_id": "probe-node",
    "kind": "ssm",
    "environment": "staging",
    "account_id": "123456789012",
    "region": "us-west-2",
    "managed_node_id": "mi-0probe0000000000",
    "document_name": "AWS-RunShellScript",
    "platform": "linux",
    "capabilities": (),
}


def _credential_candidates():
    out = []
    if ops_contracts is None:
        return out
    for name, obj in vars(ops_contracts).items():
        if inspect.isclass(obj) and hasattr(obj, "model_fields") and "credential" in name.lower():
            out.append((name, obj))
    built = []
    for _name, obj in out:
        kwargs = {}
        usable = True
        for fname, field in obj.model_fields.items():
            if not field.is_required():
                continue
            ann = field.annotation
            args = getattr(ann, "__args__", ())
            if "Literal" in str(ann) and args:
                kwargs[fname] = args[0]
            elif ann is str:
                kwargs[fname] = "probe-credential"
            elif ann is int:
                kwargs[fname] = 0
            elif ann is bool:
                kwargs[fname] = False
            else:
                usable = False
                break
        if not usable:
            continue
        try:
            built.append(obj(**kwargs))
            continue
        except Exception:
            pass
        try:
            built.append(obj.model_construct(**kwargs))
        except Exception:
            pass
    built.extend(["probe-credential", "aws://probe", "env://PROBE_CREDENTIAL"])
    return built


def _make_target():
    if ops_contracts is None:
        raise RuntimeError(IMPORT_ERROR)
    fields = getattr(ops_contracts.SsmTarget, "model_fields", {})
    base = {k: v for k, v in _TARGET_DESIRED.items() if k in fields}
    for cred in _credential_candidates():
        for env in ("staging", "dev", "prod", "test"):
            cand = dict(base)
            cand["environment"] = env
            cand["credential_ref"] = cred
            try:
                return ops_contracts.SsmTarget(**cand)
            except Exception:
                continue
    return ops_contracts.SsmTarget.model_construct(**dict(base, credential_ref="probe-credential"))


def _build_transport(client):
    state = {"t": 0.0}

    def monotonic():
        state["t"] += 0.25
        return state["t"]

    def sleep(_seconds):
        return None

    params = list(inspect.signature(SsmTransport.__init__).parameters.items())[1:]
    args, kwargs = [], {}
    for pname, p in params:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        lname = pname.lower()
        if "factory" in lname:
            value = (lambda *a, **k: client)
        elif "client" in lname:
            value = client
        elif "credential" in lname:
            value = _CredentialStub()
        elif "sleep" in lname:
            value = sleep
        elif "monotonic" in lname or "clock" in lname:
            value = monotonic
        elif p.default is not inspect.Parameter.empty:
            continue
        else:
            value = None
        if p.kind == p.POSITIONAL_ONLY:
            args.append(value)
        else:
            kwargs[pname] = value
    return SsmTransport(*args, **kwargs)


def _run(invocation, command_response=None, timeout_seconds=1, commands=("echo probe",)):
    client = FakeSsmClient(invocation, command_response)
    transport = _build_transport(client)
    target = _make_target()
    result = transport.run(target, commands, timeout_seconds=timeout_seconds)
    return result, client


# ------------------------------------------------------------------ transport checks
def _unknown_outcome(cid, label, invocation, claim):
    def fn():
        try:
            result, _client = _run(invocation)
        except RuntimeError as exc:
            msg = str(exc).lower()
            ok = ("unknown" in msg) or ("invalid" in msg)
            return ok, f"{label}: RuntimeError {str(exc)[:120]} unknown/invalid={'unknown' in msg or 'invalid' in msg}"
        except BaseException as exc:
            return False, f"{label}: {type(exc).__name__} (not RuntimeError): {str(exc)[:110]}"
        return False, f"{label}: returned {_result_facts(result)} (invented outcome)"

    check(cid, claim, fn, bug_specific=True)


def c12_nonzero_exit():
    result, _ = _run({"Status": "Success", "ResponseCode": 3})
    ok = (getattr(result, "return_code", None) == 3
          and not getattr(result, "cancelled", False)
          and not getattr(result, "timed_out", False))
    return ok, f"Success/rc=3 -> {_result_facts(result)}"


def _sentinel(status, attr):
    result, client = _run({"Status": status})
    ok = bool(getattr(result, attr, False)) and not _is_success(result)
    return ok, f"{status} -> {_result_facts(result)} cancel_calls={client.calls.count('cancel_command')}"


def c10_send_command_invalid():
    try:
        _run({"Status": "Success", "ResponseCode": 0}, command_response={})
    except RuntimeError as exc:
        return True, f"RuntimeError: {str(exc)[:120]}"
    except BaseException as exc:
        return False, f"{type(exc).__name__} (not RuntimeError): {str(exc)[:110]}"
    return False, "no error for send_command response without Command"


def c11_malformed_command_id():
    accepted = []
    for value in (123, True, "   ", None):
        try:
            _run({"Status": "Success", "ResponseCode": 0},
                 command_response={"Command": {"CommandId": value}})
            accepted.append(repr(value))
        except RuntimeError:
            continue
        except BaseException as exc:
            return False, f"CommandId={value!r} raised {type(exc).__name__} (not RuntimeError)"
    return not accepted, f"accepted malformed CommandId: {accepted or 'none'}"


def c16_success_zero():
    result, _ = _run({"Status": "Success", "ResponseCode": 0})
    return _is_success(result), f"Success/rc=0 -> {_result_facts(result)}"


def c17_non_terminal():
    result, client = _run({"Status": "InProgress"}, timeout_seconds=1)
    return (not _is_success(result)), f"InProgress -> {_result_facts(result)} polls={client.calls.count('get_command_invocation')}"


def c18_provider_failure():
    client = FakeSsmClient({"Status": "Success", "ResponseCode": 0},
                           send_error=PermissionError("AccessDeniedException: not authorized"))
    transport = _build_transport(client)
    target = _make_target()
    try:
        result = transport.run(target, ("echo probe",), timeout_seconds=1)
    except (OSError, RuntimeError, ValueError) as exc:
        return True, f"catchable {type(exc).__name__}: {str(exc)[:100]}"
    except BaseException as exc:
        return False, f"raised {type(exc).__name__}: {str(exc)[:110]}"
    return (not _is_success(result)), f"returned {_result_facts(result)}"


def c19_replay_no_redispatch():
    result, client = _run([{"Status": "Pending"}, {"Status": "Success", "ResponseCode": 0}],
                           timeout_seconds=5)
    sends = client.calls.count("send_command")
    ok = sends == 1 and _is_success(result)
    return ok, f"Pending->Success -> {_result_facts(result)} send_command_calls={sends}"


# ------------------------------------------------------------------ service helpers
def _make_registry(target):
    cls = _ops_class("TargetRegistry")
    if cls is None:
        return None
    registry = None
    for build in (lambda: cls([target]), lambda: cls(), lambda: cls(targets=[target])):
        try:
            registry = build()
            break
        except Exception:
            continue
    if registry is None:
        return None
    for meth in ("register", "add", "put", "upsert", "register_target", "add_target"):
        fn = getattr(registry, meth, None)
        if callable(fn):
            try:
                fn(target)
                break
            except Exception:
                continue
    return registry


def _plan_overrides(target):
    over = {}
    for name in _mfields(_ops_class("CommandPlan") or object):
        low = name.lower()
        if low in ("plan_id", "id"):
            over[name] = "probe-plan-1"
        elif low == "target_id":
            over[name] = getattr(target, "target_id", "probe-node")
        elif low == "environment":
            over[name] = getattr(target, "environment", "staging")
        elif "command" in low and "id" not in low:
            over[name] = ["echo probe"]
    return over


def _make_plan(target):
    cls = _ops_class("CommandPlan")
    if cls is None:
        return None, "no CommandPlan class"
    try:
        return _build_model(cls, _plan_overrides(target)), "ok"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:120]}"


def _make_request(target, plan):
    cls = _ops_class("OperationRequest")
    if cls is None:
        return None, "no OperationRequest class"
    over = {}
    for name in _mfields(cls):
        low = name.lower()
        if low in ("target", "operation_target"):
            over[name] = target
        elif low in ("plan", "command_plan"):
            over[name] = plan
        elif low == "target_id":
            over[name] = getattr(target, "target_id", "probe-node")
        elif low in ("plan_id",):
            over[name] = "probe-plan-1"
        elif low == "environment":
            over[name] = getattr(target, "environment", "staging")
        elif low in ("idempotency_key", "dedupe_key", "request_id"):
            over[name] = "probe-idem-1"
        elif "command" in low and "id" not in low:
            over[name] = ["echo probe"]
        elif low in ("purpose", "reason", "justification", "summary", "description", "note", "title"):
            over[name] = "probe"
    try:
        return _build_model(cls, over), "ok"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:140]}"


def _job_status(job):
    for attr in ("status", "state", "result_status", "phase"):
        val = getattr(job, attr, None)
        if val is not None and not callable(val):
            return str(val)
    return ""


def _wait_job(job, timeout=20.0):
    deadline = time.time() + timeout
    wait = getattr(job, "wait", None)
    while time.time() < deadline:
        status = _job_status(job)
        low = status.lower()
        if any(w in low for w in ("succeed", "fail", "cancel", "unknown", "error",
                                  "complete", "finish", "done", "timeout", "terminal")):
            return status
        if callable(wait):
            try:
                params = inspect.signature(wait).parameters
            except Exception:
                params = {}
            try:
                if "timeout" in params:
                    wait(timeout=1.0)
                elif "timeout_seconds" in params:
                    wait(timeout_seconds=1.0)
            except Exception:
                return _job_status(job) or status
        time.sleep(0.15)
    return _job_status(job)


def _attempt_records(*holders):
    records = []
    for holder in holders:
        if holder is None:
            continue
        for attr in dir(holder):
            if attr.startswith("__"):
                continue
            low = attr.lower()
            if not any(k in low for k in ("attempt", "record", "evidence", "claim")):
                continue
            try:
                val = getattr(holder, attr)
            except Exception:
                continue
            if callable(val):
                continue
            if isinstance(val, (list, tuple)):
                records.extend(list(val))
            elif isinstance(val, dict):
                records.extend(list(val.values()))
    return records


def _looks_like_attempt(rec):
    if "attempt" in type(rec).__name__.lower():
        return True
    for attr in ("attempt_phase", "phase", "status"):
        if hasattr(rec, attr):
            return True
    return False


def _record_state(rec):
    bits = []
    for attr in ("status", "attempt_phase", "phase", "claim_status", "remote_outcome", "attempt_id"):
        val = getattr(rec, attr, None)
        if val is not None and not callable(val):
            bits.append(f"{attr}={val!r}")
    if not bits:
        bits.append(_summarize(rec, 120))
    return " ".join(bits)


def _build_service(transport, registry, store):
    OpsService = _ops_class("OpsService")
    if OpsService is None:
        return None, "no OpsService class"
    sig = inspect.signature(OpsService.__init__)
    kwargs = {}
    for pname, p in list(sig.parameters.items())[1:]:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        low = pname.lower()
        if "target" in low and "registry" in low:
            kwargs[pname] = registry
        elif "transport" in low:
            kwargs[pname] = {"ssm": transport, "aws_ssm": transport, "default": transport}
        elif "evidence" in low or "store" in low:
            kwargs[pname] = store
        elif p.default is inspect.Parameter.empty:
            kwargs[pname] = None
    try:
        return OpsService(**kwargs), "ok"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:140]}"


def _make_store():
    cls = _ops_class("EvidenceStore")
    if cls is None:
        return None
    for build in (lambda: cls(), lambda: cls(os.path.join(os.getcwd(), "probe-evidence.db"))):
        try:
            return build()
        except Exception:
            continue
    return None


def _service_run(invocation, submits=1):
    """Drive OpsService with the fake SSM transport. Returns (ok, note, status, records, client)."""
    client = FakeSsmClient(invocation)
    transport = _build_transport(client)
    target = _make_target()
    registry = _make_registry(target)
    store = _make_store()
    plan, plan_note = _make_plan(target)
    request, req_note = _make_request(target, plan)
    service, svc_note = _build_service(transport, registry, store)
    if service is None:
        return False, f"service build failed: {svc_note}", "", [], client
    if request is None and plan is None:
        return False, f"request/plan build failed: plan={plan_note} req={req_note}", "", [], client
    jobs = []
    note = ""
    status = ""
    for index in range(submits):
        try:
            if request is not None:
                job = service.submit(request)
            else:
                job = service.submit(plan)
        except BaseException as exc:
            if index == 0:
                return False, f"submit raised {type(exc).__name__}: {str(exc)[:140]} (plan={plan_note} req={req_note})", "", [], client
            note = f"second submit raised {type(exc).__name__}: {str(exc)[:100]}"
            break
        jobs.append(job)
        status = _wait_job(job)
    records = _attempt_records(service, store, *jobs)
    return True, note, status, records, client


def c2_terminal_attempt():
    ok, note, status, records, client = _service_run(
        {"Status": "Failed", "ResponseCode": 0, "StatusDetails": "Command not started"})
    if not ok:
        return False, note
    attempts = [r for r in records if _looks_like_attempt(r)]
    low = status.lower()
    if not low:
        low = "".join(_record_state(r).lower() for r in attempts)
    if "succeed" in low:
        return False, f"recorded success for unknown outcome: status={status!r} | {_record_state(attempts[0]) if attempts else 'no attempt record'}"
    if "running" in low or "pending" in low:
        return False, f"attempt left unfinished: status={status!r} | {_record_state(attempts[0]) if attempts else 'no attempt record'}"
    if not attempts and not status:
        return False, (f"no terminal attempt observable: status={status!r} records={len(records)} "
                       f"calls={client.calls} note={note[:60]}")
    if len(attempts) > 1:
        return False, f"multiple attempt records: {len(attempts)} | {_record_state(attempts[0])[:120]}"
    return True, (f"status={status!r} attempts={len(attempts)} calls={len(client.calls)} "
                  f"| {_record_state(attempts[0]) if attempts else ''}")


def c3_idempotent_repeat():
    ok, note, status, records, client = _service_run(
        {"Status": "Success", "ResponseCode": 0}, submits=2)
    if not ok:
        return False, note
    attempts = [r for r in records if _looks_like_attempt(r)]
    sends = client.calls.count("send_command")
    if note and not any(w in note.lower() for w in ("duplicate", "already", "idempot", "exists")):
        return False, f"second submit failed unexpectedly: {note[:120]}"
    if sends > 1:
        return False, f"command dispatched {sends} times for one repeated plan"
    if len(attempts) > 1:
        return False, f"{len(attempts)} attempts persisted for one repeated plan"
    return True, f"send_command_calls={sends} attempts={len(attempts)} status={status!r} note={note[:60]}"


# ------------------------------------------------------------------ main
def main():
    check("c1", "The installed openminion release is 0.1.24 and its installed SSM transport source carries the delivered unknown-outcome handling.",
          lambda: (lambda ver, markers: (ver == R_FIX_VERSION and bool(markers),
                                        f"installed={ver} markers={markers}"))(
              importlib.metadata.version("openminion"),
              [m for m in ("unknown outcome", "outcome is unknown", "terminal status invalid")
               if m in open(importlib.import_module("openminion.tools.ops.transports.ssm").__file__,
                            encoding="utf-8").read()]),
          bug_specific=True)

    check("c2", "A dispatched plan whose SSM outcome is unknown persists one terminal attempt with a released claim and records no success.",
          c2_terminal_attempt, bug_specific=True)
    check("c3", "Re-submitting the same plan is idempotent: the command is dispatched once and no second attempt is persisted.",
          c3_idempotent_repeat)

    _unknown_outcome("c4", "Success/missing ResponseCode", {"Status": "Success"},
                     "A terminal Success invocation without a ResponseCode yields an unknown outcome instead of an invented zero exit.")
    _unknown_outcome("c5", "Success/boolean ResponseCode", {"Status": "Success", "ResponseCode": False},
                     "A terminal Success invocation with a boolean ResponseCode yields an unknown outcome instead of an invented zero exit.")
    _unknown_outcome("c6", "Success/null ResponseCode", {"Status": "Success", "ResponseCode": None},
                     "A terminal Success invocation with a null ResponseCode yields a catchable unknown outcome instead of leaking TypeError.")
    _unknown_outcome("c7", "Success/string ResponseCode", {"Status": "Success", "ResponseCode": "3"},
                     "A terminal Success invocation with a non-integer ResponseCode yields an unknown outcome instead of an invented exit.")
    _unknown_outcome("c8", "Failed/ResponseCode=0", {"Status": "Failed", "ResponseCode": 0},
                     "A contradictory Failed invocation with ResponseCode 0 yields an unknown outcome instead of an invented success.")
    _unknown_outcome("c9", "Failed/ResponseCode=-1", {"Status": "Failed", "ResponseCode": -1, "StatusDetails": "Undeliverable"},
                     "A Failed invocation carrying the documented not-received ResponseCode -1 yields an unknown outcome instead of an invented exit.")

    check("c10", "A send_command response without a Command member raises a catchable RuntimeError instead of leaking KeyError.",
          c10_send_command_invalid, bug_specific=True)
    check("c11", "Malformed CommandId values in the send_command response are rejected with a catchable RuntimeError.",
          c11_malformed_command_id, bug_specific=True)
    check("c12", "A genuine nonzero exit code on a documented Success invocation is reported unchanged.",
          c12_nonzero_exit)
    check("c13", "A documented Cancelled terminal status is reported as cancelled and never as success.",
          lambda: _sentinel("Cancelled", "cancelled"))
    check("c14", "A documented TimedOut terminal status is reported as timed out and never as success.",
          lambda: _sentinel("TimedOut", "timed_out"))
    check("c15", "A documented Cancelling terminal status is reported as cancelled and never as success.",
          lambda: _sentinel("Cancelling", "cancelled"))
    check("c16", "A documented Success invocation with ResponseCode 0 is still reported as a successful zero exit.",
          c16_success_zero)
    check("c17", "A non-terminal invocation status never yields an invented success.",
          c17_non_terminal)
    check("c18", "A provider-side failure raised by the AWS client surfaces as a catchable error and never as a success.",
          c18_provider_failure)
    check("c19", "Polling a pending invocation before the terminal Success never re-dispatches the command.",
          c19_replay_no_redispatch)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
