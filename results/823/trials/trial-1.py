#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #823 (AWS SSM transport outcomes)."""

from __future__ import annotations

import copy
import importlib
import importlib.metadata
import inspect
import json
import pkgutil
import sys

IMPORT_ERROR = ""
try:
    from openminion.tools.ops import contracts as ops_contracts
    from openminion.tools.ops.transports.ssm import SsmTransport
except Exception as exc:  # pragma: no cover
    ops_contracts = None
    SsmTransport = None
    IMPORT_ERROR = f"{type(exc).__name__}: {exc}"


def emit(cid, claim, passed, observed, bug_specific=False, scope="here"):
    record = {
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(record, ensure_ascii=False), flush=True)


def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        passed, observed = fn()
    except BaseException as exc:  # noqa: BLE001
        passed, observed = False, f"EXC {type(exc).__name__}: {exc}"
    emit(cid, claim, passed, observed, bug_specific, scope)


# --------------------------------------------------------------------------- helpers
class FakeSsmClient:
    """Minimal AWS SSM client double (no network, no AWS credentials)."""

    def __init__(self, invocation, command_response):
        self.invocation = invocation
        self.command_response = command_response
        self.calls = []

    def send_command(self, *args, **kwargs):
        self.calls.append("send_command")
        return copy.deepcopy(self.command_response)

    def get_command_invocation(self, *args, **kwargs):
        self.calls.append("get_command_invocation")
        return copy.deepcopy(self.invocation)

    def cancel_command(self, *args, **kwargs):
        self.calls.append("cancel_command")
        return {"CommandId": "cmd-probe-1"}

    def list_commands(self, *args, **kwargs):
        self.calls.append("list_commands")
        return {"Commands": []}

    def describe_instance_information(self, *args, **kwargs):
        self.calls.append("describe_instance_information")
        return {"InstanceInformationList": []}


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
    try:
        return ops_contracts.SsmTarget.model_construct(
            **dict(base, credential_ref="probe-credential")
        )
    except Exception as exc:
        raise RuntimeError(f"SsmTarget construction failed: {exc}") from exc


def _make_transport(invocation, command_response=None):
    client = FakeSsmClient(
        invocation,
        command_response if command_response is not None else {"Command": {"CommandId": "cmd-probe-1"}},
    )
    clock = {"t": 0.0}

    def monotonic():
        clock["t"] += 0.25
        return clock["t"]

    transport = SsmTransport(
        lambda *a, **k: "probe-credential",
        client_factory=lambda *a, **k: client,
        sleep=lambda *a, **k: None,
        monotonic=monotonic,
    )
    return transport, client


def _run(invocation, command_response=None, argv=("true",)):
    transport, client = _make_transport(invocation, command_response)
    target = _make_target()
    return transport.run(target, argv, timeout_seconds=1)


def _unknown_outcome(invocation, label):
    """Terminal invocation whose response facts must yield 'unknown outcome'."""
    try:
        result = _run(invocation)
    except RuntimeError as exc:
        return True, f"{label}: RuntimeError unknown outcome: {exc}"
    except Exception as exc:
        return False, f"{label}: raised {type(exc).__name__} (not RuntimeError): {exc}"
    return False, (
        f"{label}: returned result rc={result.return_code} "
        f"cancelled={result.cancelled} timed_out={result.timed_out}"
    )


def _sentinel(invocation, label, flag):
    """Cancellation/timeout sentinel must not be reported as invented success."""
    try:
        result = _run(invocation)
    except RuntimeError as exc:
        return True, f"{label}: unknown outcome RuntimeError: {exc}"
    except Exception as exc:
        return False, f"{label}: raised {type(exc).__name__}: {exc}"
    other = "timed_out" if flag == "cancelled" else "cancelled"
    ok = bool(getattr(result, flag)) and not bool(getattr(result, other))
    return ok, (
        f"{label}: cancelled={result.cancelled} timed_out={result.timed_out} "
        f"rc={result.return_code}"
    )


def _find_service_classes():
    found = []
    modules = []
    try:
        import openminion.tools.ops as ops_pkg

        modules.append(("openminion.tools.ops", ops_pkg))
        for info in pkgutil.iter_modules(ops_pkg.__path__):
            try:
                modules.append(
                    ("openminion.tools.ops." + info.name,
                     importlib.import_module("openminion.tools.ops." + info.name))
                )
            except Exception:
                continue
    except Exception:
        pass
    for mod_name in ("openminion.tools.ops.service",):
        try:
            modules.append((mod_name, importlib.import_module(mod_name)))
        except Exception:
            pass
    seen = set()
    for mod_name, mod in modules:
        for name, obj in vars(mod).items():
            if not inspect.isclass(obj):
                continue
            if hasattr(obj, "submit") and hasattr(obj, "_dispatch_plan"):
                key = (mod_name, name)
                if key not in seen:
                    seen.add(key)
                    found.append((mod_name, name, obj))
    return found


# --------------------------------------------------------------------------- checks
def c1():
    """Installed release must be the fixing release and carry the unknown-outcome logic."""
    version = ""
    try:
        version = importlib.metadata.version("openminion")
    except Exception:
        import openminion

        version = getattr(openminion, "__version__", "")
    from openminion.tools.ops.transports import ssm as ssm_module

    source = inspect.getsource(ssm_module)
    marker = "unknown after provider acceptance" in source
    ok = version == "0.1.24" and marker
    return ok, f"installed={version} unknown_outcome_logic_in_installed_source={marker}"


def c2():
    return _unknown_outcome(
        {"Status": "Success", "StatusDetails": "Success"}, "Success/missing ResponseCode"
    )


def c3():
    return _unknown_outcome(
        {"Status": "Success", "StatusDetails": "Success", "ResponseCode": False},
        "Success/boolean ResponseCode",
    )


def c4():
    return _unknown_outcome(
        {"Status": "Success", "StatusDetails": "Success", "ResponseCode": None},
        "Success/null ResponseCode",
    )


def c5():
    return _unknown_outcome(
        {"Status": "Success", "StatusDetails": "Success", "ResponseCode": "0"},
        "Success/string ResponseCode",
    )


def c6():
    return _unknown_outcome(
        {"Status": "Failed", "StatusDetails": "Command failed", "ResponseCode": 0},
        "Failed/ResponseCode=0",
    )


def c7():
    return _unknown_outcome(
        {"Status": "Failed", "StatusDetails": "Undeliverable", "ResponseCode": -1},
        "Failed/ResponseCode=-1",
    )


def c8():
    try:
        result = _run({"Status": "Failed", "StatusDetails": "Command failed", "ResponseCode": 3})
    except Exception as exc:
        return False, f"raised {type(exc).__name__}: {exc}"
    ok = (
        result.return_code == 3
        and not result.cancelled
        and not result.timed_out
    )
    return ok, f"rc={result.return_code} cancelled={result.cancelled} timed_out={result.timed_out}"


def c9():
    return _sentinel(
        {"Status": "Cancelled", "StatusDetails": "Cancelled", "ResponseCode": 0},
        "Cancelled",
        "cancelled",
    )


def c10():
    return _sentinel(
        {"Status": "TimedOut", "StatusDetails": "Execution Timed Out", "ResponseCode": 0},
        "TimedOut",
        "timed_out",
    )


def c11():
    return _sentinel(
        {"Status": "Cancelling", "StatusDetails": "Cancelling", "ResponseCode": 0},
        "Cancelling",
        "cancelled",
    )


def c12():
    try:
        _run({"Status": "Success", "ResponseCode": 0}, command_response={})
    except RuntimeError as exc:
        return True, f"RuntimeError: {exc}"
    except Exception as exc:
        return False, f"raised {type(exc).__name__} (not RuntimeError): {exc}"
    return False, "no exception: malformed send_command response accepted"


def c13():
    for bad in (123, True, "   "):
        try:
            _run(
                {"Status": "Success", "ResponseCode": 0},
                command_response={"Command": {"CommandId": bad}},
            )
        except RuntimeError as exc:
            continue
        except Exception as exc:
            return False, f"CommandId={bad!r} raised {type(exc).__name__} (not RuntimeError): {exc}"
        return False, f"CommandId={bad!r} accepted without error"
    return True, "malformed CommandId values (123, True, '   ') all rejected with RuntimeError"


def c16():
    """Positive control: genuine Success with ResponseCode 0 still yields exit 0."""
    try:
        result = _run({"Status": "Success", "StatusDetails": "Success", "ResponseCode": 0})
    except Exception as exc:
        return False, f"raised {type(exc).__name__}: {exc}"
    ok = (
        result.return_code == 0
        and not result.cancelled
        and not result.timed_out
    )
    return ok, f"rc={result.return_code} cancelled={result.cancelled} timed_out={result.timed_out}"


def c17():
    """Non-terminal status must not produce an invented terminal outcome."""
    try:
        result = _run({"Status": "InProgress", "StatusDetails": "InProgress", "ResponseCode": None})
    except Exception as exc:
        return True, f"non-terminal status raised {type(exc).__name__}: {exc}"
    return False, f"non-terminal status returned rc={result.return_code}"


def c14():
    """DISCOVERY: locate OpsService class and constructor signature."""
    found = _find_service_classes()
    if not found:
        return False, "no class with submit/_dispatch_plan found"
    parts = []
    for mod_name, name, obj in found[:3]:
        try:
            sig = str(inspect.signature(obj.__init__))
        except Exception:
            sig = "(?)"
        parts.append(f"{mod_name}.{name}{sig}")
    return True, " | ".join(parts)


def c15():
    """DISCOVERY: OpsService method signatures relevant to plan attempts."""
    found = _find_service_classes()
    if not found:
        return False, "no OpsService class found"
    _mod, _name, obj = found[0]
    parts = []
    for meth in ("submit", "_dispatch_plan", "_finish_plan_result", "build_evidence"):
        fn = getattr(obj, meth, None)
        if fn is None:
            continue
        try:
            parts.append(f"{meth}{inspect.signature(fn)}")
        except Exception:
            parts.append(f"{meth}(?)")
    return True, " | ".join(parts)[:300]


def c16b():
    """DISCOVERY: module-level helpers for plans/attempts/evidence/store."""
    names = []
    for mod_name in ("openminion.tools.ops.service", "openminion.tools.ops"):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        for name, obj in vars(mod).items():
            if name.startswith("_"):
                continue
            if inspect.isfunction(obj) or inspect.isclass(obj):
                names.append(f"{mod_name.rsplit('.', 1)[-1]}.{name}")
    return True, ",".join(sorted(set(names)))[:300]


def main():
    check(
        "c1",
        "The installed release is the fixing release 0.1.24 and carries the unknown-outcome SSM logic.",
        c1,
        bug_specific=True,
    )
    check(
        "c2",
        "A terminal Success invocation without ResponseCode yields unknown outcome instead of an invented exit 0.",
        c2,
        bug_specific=True,
    )
    check(
        "c3",
        "A terminal Success invocation with boolean ResponseCode yields unknown outcome instead of coercing False to exit 0.",
        c3,
        bug_specific=True,
    )
    check(
        "c4",
        "A terminal Success invocation with null ResponseCode yields unknown outcome instead of raising an uncaught TypeError.",
        c4,
        bug_specific=True,
    )
    check(
        "c5",
        "A terminal Success invocation with a non-integer ResponseCode yields unknown outcome.",
        c5,
        bug_specific=True,
    )
    check(
        "c6",
        "A Failed invocation paired with ResponseCode 0 yields unknown outcome instead of a succeeded exit.",
        c6,
        bug_specific=True,
    )
    check(
        "c7",
        "A Failed invocation with the documented not-started sentinel ResponseCode -1 yields unknown outcome instead of an observed exit.",
        c7,
        bug_specific=True,
    )
    check(
        "c8",
        "A Failed invocation with a genuine nonzero ResponseCode keeps that real exit code without invented success.",
        c8,
    )
    check(
        "c9",
        "A Cancelled invocation is reported as cancelled, never as a successful exit.",
        c9,
    )
    check(
        "c10",
        "A TimedOut invocation is reported as timed out, never as a successful exit.",
        c10,
    )
    check(
        "c11",
        "A Cancelling invocation is not reported as an invented successful exit.",
        c11,
    )
    check(
        "c12",
        "A malformed send_command response is rejected with a handled RuntimeError instead of an escaping KeyError.",
        c12,
        bug_specific=True,
    )
    check(
        "c13",
        "Malformed send_command CommandId values are rejected with a handled RuntimeError.",
        c13,
        bug_specific=True,
    )
    check(
        "c14",
        "DISCOVERY: locate OpsService class and constructor signature.",
        c14,
    )
    check(
        "c15",
        "DISCOVERY: OpsService method signatures relevant to plan attempts.",
        c15,
    )
    check(
        "c16",
        "DISCOVERY: module-level helpers for plans/attempts/evidence/store.",
        c16b,
    )
    check(
        "c17",
        "A genuine Success invocation with ResponseCode 0 still returns exit code 0 (no regression).",
        c16,
    )
    check(
        "c18",
        "A non-terminal status never yields an invented terminal outcome.",
        c17,
    )
    print("DONE")


if __name__ == "__main__":
    main()
