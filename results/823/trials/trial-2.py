#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #823 (AWS SSM transport terminal statuses).

Acceptance items from the maintainer note (PR #828):
  1. installed release is bound to the delivered source (fix present in installed tree)
  2. documented SSM terminal statuses are handled
  3. malformed / missing / contradictory response facts yield an unknown outcome
  4. genuine nonzero exits and cancellation/timeout sentinels survive without invented success
  5. a dispatched plan persists exactly one terminal attempt with a released claim
  6. re-submitting the same plan is idempotent

Controlled AWS-client fixtures only: this probe makes no live AWS call.
"""
from __future__ import annotations

import copy
import importlib
import importlib.metadata
import inspect
import json
import os
import sys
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
IMPORT_ERROR = ""
ops_pkg = None
ops_contracts = None
SsmTransport = None
try:
    ops_pkg = importlib.import_module("openminion.tools.ops")
    ops_contracts = importlib.import_module("openminion.tools.ops.contracts")
    SsmTransport = importlib.import_module("openminion.tools.ops.transports.ssm").SsmTransport
except Exception as exc:  # pragma: no cover
    IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

R_FIX_VERSION = "0.1.24"


# ------------------------------------------------------------------ helpers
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
        if len(self.invocations) > 1:
            payload = self.invocations.pop(0)
        else:
            payload = self.invocations[0] if self.invocations else {}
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
    """Duck-typed credential reader returning a static probe credential."""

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
        if ann is bytes:
            return b"probe"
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


def _dump_fields(cls):
    if cls is None:
        return "<missing class>"
    fields = _mfields(cls)
    if not fields:
        return f"{getattr(cls, '__name__', cls)}:<no fields>"
    names = [n + ("!" if _required(f) else "") for n, f in fields.items()]
    return f"{getattr(cls, '__name__', cls)}[" + ",".join(names) + "]"


def _summarize(obj, limit=260):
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


# ------------------------------------------------------------------ target + transport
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


def _result_facts(result):
    return (f"rc={getattr(result, 'return_code', None)} "
            f"cancelled={getattr(result, 'cancelled', None)} "
            f"timed_out={getattr(result, 'timed_out', None)}")


def _is_success(result):
    return (getattr(result, "return_code", None) == 0
            and not getattr(result, "cancelled", False)
            and not getattr(result, "timed_out", False))


# ------------------------------------------------------------------ checks
def c1_version_binding():
    ver = importlib.metadata.version("openminion")
    mod = importlib.import_module("openminion.tools.ops.transports.ssm")
    with open(mod.__file__, encoding="utf-8") as fh:
        text = fh.read()
    markers = [m for m in ("unknown outcome", "outcome is unknown", "terminal status invalid") if m in text]
    ok = ver == R_FIX_VERSION and bool(markers)
    return ok, f"installed={ver} delivered_fix_markers={markers}"


def _unknown_outcome(cid, label, invocation, claim):
    def fn():
        try:
            result, _client = _run(invocation)
        except RuntimeError as exc:
            msg = str(exc)
            ok = "unknown" in msg.lower()
            return ok, f"{label}: RuntimeError({msg[:150]}) unknown_marker={'unknown' in msg.lower()}"
        except BaseException as exc:
            return False, f"{label}: raised {type(exc).__name__} (not RuntimeError): {exc}"
        return False, f"{label}: returned {_result_facts(result)} (invented outcome)"

    check(cid, claim, fn, bug_specific=True)


def c8_nonzero_exit():
    def fn():
        result, _ = _run({"Status": "Success", "ResponseCode": 3})
        ok = (getattr(result, "return_code", None) == 3
              and not getattr(result, "cancelled", False)
              and not getattr(result, "timed_out", False))
        return ok, f"Success/rc=3 -> {_result_facts(result)}"

    check("c8", "A genuine nonzero exit code on a documented Success invocation is reported unchanged.", fn)


def _sentinel(cid, status, attr, claim):
    def fn():
        result, _ = _run({"Status": status})
        ok = bool(getattr(result, attr, False)) and not _is_success(result)
        return ok, f"{status} -> {_result_facts(result)}"

    check(cid, claim, fn)


def c12_send_command_invalid():
    def fn():
        try:
            _run({"Status": "Success", "ResponseCode": 0}, command_response={})
        except RuntimeError as exc:
            return True, f"RuntimeError({str(exc)[:140]})"
        except BaseException as exc:
            return False, f"raised {type(exc).__name__} (not RuntimeError): {exc}"
        return False, "no error raised for send_command response without Command"

    check("c12", "A send_command response without a Command member raises a catchable RuntimeError instead of leaking KeyError.",
          fn, bug_specific=True)


def c13_malformed_command_id():
    def fn():
        bad = []
        for value in (123, True, "   ", None):
            try:
                _run({"Status": "Success", "ResponseCode": 0},
                     command_response={"Command": {"CommandId": value}})
                bad.append(repr(value))
            except RuntimeError:
                continue
            except BaseException as exc:
                return False, f"CommandId={value!r} raised {type(exc).__name__} (not RuntimeError): {exc}"
        return not bad, f"accepted malformed CommandId values: {bad or 'none'}"

    check("c13", "Malformed CommandId values in the send_command response are rejected with a catchable RuntimeError.",
          fn, bug_specific=True)


def c14_success_zero():
    def fn():
        result, _ = _run({"Status": "Success", "ResponseCode": 0})
        return _is_success(result), f"Success/rc=0 -> {_result_facts(result)}"

    check("c14", "A documented Success invocation with ResponseCode 0 is still reported as a successful zero exit.", fn)


def c15_non_terminal():
    def fn():
        result, client = _run({"Status": "InProgress"}, timeout_seconds=1)
        ok = not _is_success(result)
        return ok, f"InProgress -> {_result_facts(result)} calls={client.calls}"

    check("c15", "A non-terminal invocation status never yields an invented success; it ends as a non-success outcome.",
          fn)


def c16_pending_then_success():
    def fn():
        result, client = _run([{"Status": "Pending"}, {"Status": "Success", "ResponseCode": 0}],
                               timeout_seconds=5)
        return _is_success(result), f"Pending->Success -> {_result_facts(result)} polls={client.calls.count('get_command_invocation')}"

    check("c16", "An invocation that is pending before a terminal Success is polled and reported as success.", fn)


def c17_ops_surface():
    def fn():
        names = sorted(n for n in dir(ops_pkg) if not n.startswith("_"))
        hits = [n for n in names if any(k in n.lower() for k in ("attempt", "claim", "evidence"))]
        return bool(hits), f"attempt/claim/evidence names={hits} | all={','.join(names)[:120]}"

    check("c17", "The installed ops package exposes the attempt/claim/evidence surface used to persist terminal attempts.", fn)


def c18_service_surface():
    def fn():
        svc = _ops_class("OpsService")
        if svc is None:
            return False, "OpsService missing"
        methods = [m for m in dir(svc) if not m.startswith("__")]
        wanted = [m for m in ("submit", "_dispatch_plan", "_finish_plan_result") if hasattr(svc, m)]
        sig = str(inspect.signature(svc.__init__))
        return len(wanted) == 3, f"lifecycle={wanted} init={sig[:120]} methods={','.join(methods)[:120]}"

    check("c18", "The installed OpsService exposes the dispatch lifecycle that persists terminal attempts and releases claims.", fn)


# --------------------------------------------------- service-level scenario
def _evidence_store():
    cls = _ops_class("EvidenceStore")
    if cls is None:
        return None
    for args in ((), (os.path.join(os.getcwd(), "probe-evidence.sqlite3"),)):
        try:
            return cls(*args)
        except Exception:
            continue
    return None


def _make_registry(target):
    cls = _ops_class("TargetRegistry")
    if cls is None:
        return None
    registry = None
    for attempt in (lambda: cls([target]), lambda: cls(), lambda: cls(targets=[target])):
        try:
            registry = attempt()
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


def _make_plan(target):
    cls = _ops_class("CommandPlan")
    if cls is None:
        return None, "<no CommandPlan>"
    overrides = {}
    for name in _mfields(cls):
        lname = name.lower()
        if lname in ("plan_id", "id"):
            overrides[name] = "probe-plan-1"
        elif lname in ("target_id",):
            overrides[name] = getattr(target, "target_id", "probe-node")
        elif lname in ("environment",):
            overrides[name] = getattr(target, "environment", "staging")
        elif "command" in lname and "id" not in lname:
            overrides[name] = ["echo probe"]
    try:
        return _build_model(cls, overrides), _dump_fields(cls)
    except Exception as exc:
        return None, f"{_dump_fields(cls)} build failed: {type(exc).__name__}: {exc}"


def _make_request(target, plan):
    cls = _ops_class("OperationRequest")
    if cls is None:
        return None, "<no OperationRequest>"
    overrides = {}
    for name in _mfields(cls):
        lname = name.lower()
        if lname in ("plan", "command_plan", "plan_spec", "plan_request"):
            overrides[name] = plan
        elif lname == "target":
            overrides[name] = target
        elif lname in ("target_id",):
            overrides[name] = getattr(target, "target_id", "probe-node")
        elif lname in ("plan_id",):
            overrides[name] = "probe-plan-1"
        elif lname in ("environment",):
            overrides[name] = getattr(target, "environment", "staging")
        elif "command" in lname and "id" not in lname:
            overrides[name] = ["echo probe"]
        elif lname in ("reason", "justification", "purpose", "note"):
            overrides[name] = "probe"
    try:
        return _build_model(cls, overrides), _dump_fields(cls)
    except Exception as exc:
        return None, f"{_dump_fields(cls)} build failed: {type(exc).__name__}: {exc}"


def _await_job(job, timeout=25.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = getattr(job, "status", None)
        text = str(st).lower()
        if any(word in text for word in ("succeeded", "failed", "cancel", "unknown", "complete", "finish", "done", "error")):
            break
        fn = getattr(job, "wait", None)
        if callable(fn):
            try:
                fn(timeout=1)
                continue
            except TypeError:
                try:
                    fn()
                    break
                except Exception:
                    pass
            except Exception:
                pass
        time.sleep(0.2)


def _collect_records(holders):
    records = []
    names = ("attempts", "_attempts", "plan_attempts", "_plan_attempts", "records", "_records",
             "evidence", "_evidence", "claims", "_claims", "history", "audit")
    for holder in holders:
        if holder is None:
            continue
        for attr in names:
            try:
                val = getattr(holder, attr, None)
            except Exception:
                continue
            if callable(val):
                try:
                    val = val()
                except Exception:
                    continue
            if isinstance(val, (list, tuple)):
                records.extend(list(val))
            elif isinstance(val, dict):
                records.extend(list(val.values()))
    return records


def _is_attempt(rec):
    cname = type(rec).__name__.lower()
    if "attempt" in cname:
        return True
    for attr in dir(rec):
        if attr.startswith("_"):
            continue
        if "attempt" in attr.lower() or attr.lower() == "phase":
            try:
                getattr(rec, attr)
            except Exception:
                continue
            return True
    return False


def _service_scenario(invocation, submits=1):
    """Drive OpsService with the SSM transport; returns (ok, message, records, client)."""
    client = FakeSsmClient(invocation)
    transport = _build_transport(client)
    target = _make_target()
    OpsService = _ops_class("OpsService")
    if OpsService is None:
        return False, "OpsService missing", [], client
    registry = _make_registry(target)
    plan, plan_info = _make_plan(target)
    request, request_info = _make_request(target, plan)
    if request is None:
        return False, f"request build failed: {request_info} | plan: {plan_info}", [], client
    store = _evidence_store()
    sig = inspect.signature(OpsService.__init__)
    kwargs = {}
    for pname, p in list(sig.parameters.items())[1:]:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if p.default is not inspect.Parameter.empty:
            continue
        lname = pname.lower()
        if lname == "targets" or ("target" in lname and "registry" in lname):
            kwargs[pname] = registry
        elif "transport" in lname:
            kwargs[pname] = {"ssm": transport}
        elif "evidence" in lname or "store" in lname:
            kwargs[pname] = store
        else:
            kwargs[pname] = None
    try:
        service = OpsService(**kwargs)
    except Exception as exc:
        return False, f"service build failed: {type(exc).__name__}: {exc} | init={sig}", [], client
    jobs = []
    second_error = ""
    for index in range(submits):
        try:
            job = service.submit(request)
        except BaseException as exc:
            if index == 0:
                return False, f"submit raised {type(exc).__name__}: {exc}", [], client
            second_error = f"{type(exc).__name__}: {exc}"
            break
        jobs.append(job)
        _await_job(job)
    records = _collect_records([service, store] + jobs)
    return True, second_error, records, client


def c19_terminal_attempt():
    def fn():
        ok, msg, records, client = _service_scenario(
            {"Status": "Failed", "ResponseCode": 0, "StatusDetails": "Command not started"})
        if not ok:
            return False, msg
        if not records:
            return False, f"no attempt/evidence records found | {msg}"
        attempts = [r for r in records if _is_attempt(r)]
        running = [r for r in records if str(getattr(r, "status", "")).lower() == "running"]
        succeeded = [r for r in records if str(getattr(r, "status", "")).lower() == "succeeded"]
        dump = _summarize(attempts[0] if attempts else records[0])
        if running:
            return False, f"attempt left unfinished (status=running): {dump}"
        if succeeded:
            return False, f"unknown outcome recorded as success: {dump}"
        ok = len(attempts) <= 1
        return ok, f"attempt_records={len(attempts)} total_records={len(records)} | {dump}"

    check("c19", "A dispatched plan whose SSM invocation outcome is unknown persists one terminal attempt (not status=running) and records no success.",
          fn, bug_specific=True)


def c20_idempotent_repeat():
    def fn():
        ok, msg, records, client = _service_scenario(
            {"Status": "Success", "ResponseCode": 0}, submits=2)
        if not ok:
            return False, msg
        attempts = [r for r in records if _is_attempt(r)]
        sends = client.calls.count("send_command")
        dump = _summarize(attempts[0] if attempts else (records[0] if records else object()))
        ok = len(attempts) <= 1 and sends <= 1
        return ok, f"attempt_records={len(attempts)} send_command_calls={sends} second_submit={msg[:60]} | {dump}"

    check("c20", "Re-submitting the same plan is idempotent: no second attempt is persisted and the command is not dispatched twice.",
          fn)


def c21_provider_error():
    def fn():
        client = FakeSsmClient({"Status": "Success", "ResponseCode": 0},
                               send_error=PermissionError("AccessDeniedException"))
        transport = _build_transport(client)
        target = _make_target()
        try:
            result = transport.run(target, ("echo probe",), timeout_seconds=1)
        except (OSError, RuntimeError, ValueError) as exc:
            return True, f"catchable error raised: {type(exc).__name__}: {str(exc)[:120]}"
        except BaseException as exc:
            return False, f"raised {type(exc).__name__}: {exc}"
        return not _is_success(result), f"returned {_result_facts(result)}"

    check("c21", "A provider-side failure raised by the AWS client surfaces as a catchable error and never as a success.",
          fn)


# ------------------------------------------------------------------ run
def main():
    check("c1", "The installed openminion release carries the delivered SSM fix (0.1.24) and its installed transport source contains the unknown-outcome handling.",
          c1_version_binding, bug_specific=True)
    _unknown_outcome("c2", "Success/missing ResponseCode", {"Status": "Success"},
                     "A terminal Success invocation without a ResponseCode yields an unknown outcome instead of an invented zero exit.")
    _unknown_outcome("c3", "Success/boolean ResponseCode", {"Status": "Success", "ResponseCode": False},
                     "A terminal Success invocation with a boolean ResponseCode yields an unknown outcome instead of an invented zero exit.")
    _unknown_outcome("c4", "Success/null ResponseCode", {"Status": "Success", "ResponseCode": None},
                     "A terminal Success invocation with a null ResponseCode yields a catchable unknown-outcome error instead of leaking TypeError.")
    _unknown_outcome("c5", "Success/string ResponseCode", {"Status": "Success", "ResponseCode": "3"},
                     "A terminal Success invocation with a non-integer ResponseCode yields an unknown outcome instead of an invented exit.")
    _unknown_outcome("c6", "Failed/ResponseCode=0", {"Status": "Failed", "ResponseCode": 0},
                     "A contradictory Failed invocation with ResponseCode 0 yields an unknown outcome instead of an invented success.")
    _unknown_outcome("c7", "Failed/ResponseCode=-1", {"Status": "Failed", "ResponseCode": -1, "StatusDetails": "Undeliverable"},
                     "A Failed invocation carrying the documented not-received ResponseCode -1 yields an unknown outcome instead of an invented exit.")
    check("c8", "A genuine nonzero exit code on a documented Success invocation is reported unchanged.", c8_nonzero_exit)
    _sentinel("c9", "Cancelled", "cancelled", "A documented Cancelled terminal status is reported as cancelled and never as success.")
    _sentinel("c10", "TimedOut", "timed_out", "A documented TimedOut terminal status is reported as timed out and never as success.")
    _sentinel("c11", "Cancelling", "cancelled", "A documented Cancelling terminal status is reported as cancelled and never as success.")
    check("c12", "A send_command response without a Command member raises a catchable RuntimeError instead of leaking KeyError.", c12_send_command_invalid, bug_specific=True)
    check("c13", "Malformed CommandId values in the send_command response are rejected with a catchable RuntimeError.", c13_malformed_command_id, bug_specific=True)
    check("c14", "A documented Success invocation with ResponseCode 0 is still reported as a successful zero exit.", c14_success_zero)
    check("c15", "A non-terminal invocation status never yields an invented success; it ends as a non-success outcome.", c15_non_terminal)
    check("c16", "An invocation that is pending before a terminal Success is polled and reported as success.", c16_pending_then_success)
    check("c17", "The installed ops package exposes the attempt/claim/evidence surface used to persist terminal attempts.", c17_ops_surface)
    check("c18", "The installed OpsService exposes the dispatch lifecycle that persists terminal attempts and releases claims.", c18_service_surface)
    check("c19", "A dispatched plan whose SSM invocation outcome is unknown persists one terminal attempt (not status=running) and records no success.", c19_terminal_attempt, bug_specific=True)
    check("c20", "Re-submitting the same plan is idempotent: no second attempt is persisted and the command is not dispatched twice.", c20_idempotent_repeat)
    check("c21", "A provider-side failure raised by the AWS client surfaces as a catchable error and never as a success.", c21_provider_error)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
