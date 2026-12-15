#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #612.

An `async def` handler decorated with `@tool` was executed without ever being
awaited, so the caller received a coroutine object instead of the handler's
resolved output.

The maintainer's acceptance note asks for verification *through the actual
ordinary brain caller* (brain adapter tool-results path); the shared
tool-execution path was delivered separately (PR #614, in 0.1.19).

R_PREV = 0.1.24 (negative control)   R_FIX = 0.1.25 (first release with #833)
"""
from __future__ import annotations

import asyncio
import dataclasses
import importlib
import inspect
import json
import re
import signal
import time
import warnings


def emit(cid, claim, ok, observed, bug_specific, scope):
    print("CHECK " + json.dumps({
        "id": cid,
        "claim": claim,
        "pass": bool(ok),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }, ensure_ascii=False), flush=True)


def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        out = fn()
    except BaseException as exc:  # noqa: BLE001
        emit(cid, claim, False, f"{type(exc).__name__}: {exc}", bug_specific, scope)
        return False
    if isinstance(out, tuple) and len(out) == 3:
        ok, observed, sc = out
    else:
        ok, observed = out
        sc = scope
    emit(cid, claim, ok, observed, bug_specific, sc)
    return bool(ok)


try:
    from openminion.modules.tool.base import ToolExecutionContext
    from openminion.modules.tool.errors import ToolRuntimeError
    from openminion.modules.tool.framework import ToolFamilySpec, derive_tool_specs
    from openminion.modules.tool.registry import ToolRegistry
    from openminion.modules.tool.runtime.registry_toolspec import execute_tool_spec_call
    from openminion.tools import tool
    IMPORT_ERROR = None
except BaseException as exc:  # noqa: BLE001
    IMPORT_ERROR = f"{type(exc).__name__}: {exc}"


CALLS = []
CLEANUP = {"started": False, "done": False}


def _fixtures():
    @tool(name="verify.add_async", idempotent=True)
    async def add_async(a: int, b: int, /) -> int:
        CALLS.append(("add_async", a, b))
        await asyncio.sleep(0)
        return a + b

    @tool(name="verify.add_sync", idempotent=True)
    def add_sync(a: int, b: int, /) -> int:
        CALLS.append(("add_sync", a, b))
        return a + b

    @tool(name="verify.async_runtime_error", idempotent=True)
    async def async_runtime_error(a: int, /) -> int:
        CALLS.append(("async_runtime_error", a))
        raise ToolRuntimeError("async runtime error detail")

    @tool(name="verify.async_value_error", idempotent=True)
    async def async_value_error(a: int, /) -> int:
        CALLS.append(("async_value_error", a))
        raise ValueError("async value error detail")

    @tool(name="verify.async_slow", idempotent=True)
    async def async_slow(a: int, /) -> int:
        CLEANUP["started"] = True
        try:
            await asyncio.sleep(30)
        finally:
            CLEANUP["done"] = True
        return a

    return {
        "add_async": add_async,
        "add_sync": add_sync,
        "async_runtime_error": async_runtime_error,
        "async_value_error": async_value_error,
        "async_slow": async_slow,
    }


FX = _fixtures() if IMPORT_ERROR is None else {}


def _guess_value(name, ann):
    n = str(name).lower()
    a = str(ann).lower()
    if "tool_call" in n:
        return "probe-tool-call"
    if "session" in n:
        return "probe-session"
    if "user" in n or "actor" in n or "author" in n:
        return "probe-user"
    if "channel" in n:
        return "console"
    if "target" in n:
        return "cli-user"
    if "bool" in a:
        return False
    if "float" in a:
        return 0.0
    if "int" in a:
        return 0
    if "str" in a:
        return "probe"
    if "dict" in a or "mapping" in a:
        return {}
    if "list" in a or "sequence" in a:
        return []
    return None


def _make_context(ctx_cls):
    kwargs = {}
    try:
        fields = dataclasses.fields(ctx_cls)
    except TypeError:
        return ctx_cls()
    for f in fields:
        if f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING:
            continue
        kwargs[f.name] = _guess_value(f.name, f.type)
    try:
        return ctx_cls(**kwargs)
    except Exception:
        return ctx_cls()


def _brain_results():
    return importlib.import_module("openminion.modules.brain.adapters.tool.results")


def _brain_call(decl, args):
    br = _brain_results()
    fn = getattr(br, "run_tool_spec", None)
    if fn is None:
        raise LookupError("run_tool_spec missing from brain adapters tool results")
    sig = inspect.signature(fn, eval_str=True)
    params = sig.parameters
    specs = list(derive_tool_specs(ToolFamilySpec(module_id="verify", tools=(decl,))))
    name = getattr(decl, "name", "") or ""
    spec = None
    for s in specs:
        if getattr(s, "name", "") == name:
            spec = s
            break
    if spec is None and specs:
        spec = specs[0]
    if spec is None:
        raise LookupError("no ToolSpec derived for " + name)
    reg = ToolRegistry()
    try:
        reg.add(spec)
    except Exception:
        pass
    ctx_cls = params["context"].annotation if "context" in params else None
    if ctx_cls is not None:
        ctx = _make_context(ctx_cls)
    else:
        ctx = ToolExecutionContext(channel="console", target="cli-user", metadata={})
    kwargs = {
        "spec": spec,
        "validated_args": dict(args),
        "context": ctx,
        "start_time": time.monotonic(),
        "background_write_authorized": True,
        "tool_name": name,
    }
    kwargs = {k: v for k, v in kwargs.items() if k in params}
    for pname, p in params.items():
        if pname not in kwargs and p.default is inspect.Parameter.empty:
            kwargs[pname] = _guess_value(pname, p.annotation)
    return fn(**kwargs)


def _has_awaitable(obj, depth=0):
    if depth > 6:
        return False
    if inspect.iscoroutine(obj) or inspect.isawaitable(obj):
        return True
    if isinstance(obj, dict):
        return any(_has_awaitable(v, depth + 1) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return any(_has_awaitable(v, depth + 1) for v in obj)
    return False


def _has_five(obj, depth=0):
    if depth > 6:
        return False
    if isinstance(obj, bool):
        return False
    if isinstance(obj, (int, float)) and obj == 5:
        return True
    if isinstance(obj, str):
        return bool(re.search(r'"?result"?\s*[:=]\s*5\b', obj))
    if isinstance(obj, dict):
        return any(_has_five(v, depth + 1) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return any(_has_five(v, depth + 1) for v in obj)
    return False


def _text(obj):
    try:
        return json.dumps(obj, default=repr)
    except Exception:
        return repr(obj)


def _keys(obj):
    if isinstance(obj, dict):
        return list(obj.keys())[:8]
    return type(obj).__name__


def c0_inventory():
    br = _brain_results()
    fn = getattr(br, "run_tool_spec", None)
    if fn is None:
        return False, "run_tool_spec missing from brain adapters tool results"
    sig = inspect.signature(fn, eval_str=True)
    ctx_cls = sig.parameters["context"].annotation if "context" in params_ok(sig) else None
    try:
        fields = [f.name for f in dataclasses.fields(ctx_cls)]
    except Exception:
        fields = []
    return True, f"run_tool_spec({list(sig.parameters)}) ctx={getattr(ctx_cls,'__name__',ctx_cls)} ctxfields={fields[:8]}"


def params_ok(sig):
    return sig.parameters


def c1_brain_async_resolved():
    CALLS.clear()
    out = _brain_call(FX["add_async"].tool_decl, {"a": 2, "b": 3})
    aw = _has_awaitable(out)
    five = _has_five(out)
    ok = (not aw) and five and CALLS == [("add_async", 2, 3)]
    return ok, f"calls={CALLS} awaitable={aw} has5={five} keys={_keys(out)}"


def c2_brain_existing_loop():
    CALLS.clear()

    async def main():
        return _brain_call(FX["add_async"].tool_decl, {"a": 2, "b": 3})

    out = asyncio.run(main())
    aw = _has_awaitable(out)
    five = _has_five(out)
    ok = (not aw) and five
    return ok, f"in-loop awaitable={aw} has5={five} keys={_keys(out)}"


def c3_brain_sync_neighbour():
    CALLS.clear()
    out = _brain_call(FX["add_sync"].tool_decl, {"a": 2, "b": 3})
    aw = _has_awaitable(out)
    five = _has_five(out)
    ok = (not aw) and five and CALLS == [("add_sync", 2, 3)]
    return ok, f"sync calls={CALLS} awaitable={aw} has5={five}"


def c4_brain_cancellation_finally():
    CLEANUP["started"] = False
    CLEANUP["done"] = False
    if not hasattr(signal, "SIGALRM"):
        return False, "SIGALRM unavailable on this platform"
    old = signal.signal(signal.SIGALRM, _alarm)

    def _alarm(signum, frame):
        raise KeyboardInterrupt("probe interrupt")

    start = time.monotonic()
    interrupted = False
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.5)
        try:
            _brain_call(FX["async_slow"].tool_decl, {"a": 1})
        except KeyboardInterrupt:
            interrupted = True
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    elapsed = time.monotonic() - start
    stop = time.monotonic() + 3.0
    while not CLEANUP["done"] and time.monotonic() < stop:
        time.sleep(0.05)
    ok = bool(CLEANUP["started"]) and bool(CLEANUP["done"])
    return ok, f"started={CLEANUP['started']} finally_cleanup={CLEANUP['done']} interrupted={interrupted} elapsed={elapsed:.1f}s"


def c5_brain_tool_runtime_error():
    CALLS.clear()
    out = _brain_call(FX["async_runtime_error"].tool_decl, {"a": 1})
    text = _text(out)
    ok = "async runtime error detail" in text and not _has_awaitable(out)
    return ok, f"detail_in_envelope={'async runtime error detail' in text} awaitable={_has_awaitable(out)} keys={_keys(out)}"


def c6_brain_normal_failure():
    CALLS.clear()
    out = _brain_call(FX["async_value_error"].tool_decl, {"a": 1})
    text = _text(out)
    ok = "async value error detail" in text and not _has_awaitable(out)
    return ok, f"detail_in_envelope={'async value error detail' in text} awaitable={_has_awaitable(out)} keys={_keys(out)}"


def c7_shared_path_async():
    reg = ToolRegistry()
    for spec in derive_tool_specs(ToolFamilySpec(module_id="verify", tools=(FX["add_async"].tool_decl,))):
        reg.add(spec)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        res = execute_tool_spec_call(
            tool=reg.get("verify.add_async"),
            arguments={"a": 2, "b": 3},
            context=ToolExecutionContext(channel="console", target="cli-user", metadata={}),
        )
    never = [str(w.message) for w in caught if "never awaited" in str(w.message)]
    data = getattr(res, "data", None)
    ok = bool(res.ok) and isinstance(data, dict) and data.get("result") == 5 and not never
    return ok, f"ok={res.ok} data={data} never_awaited={never}"


def c8_shared_path_error_neighbour():
    reg = ToolRegistry()
    for spec in derive_tool_specs(ToolFamilySpec(module_id="verify", tools=(FX["async_value_error"].tool_decl,))):
        reg.add(spec)
    res = execute_tool_spec_call(
        tool=reg.get("verify.async_value_error"),
        arguments={"a": 1},
        context=ToolExecutionContext(channel="console", target="cli-user", metadata={}),
    )
    blob = f"{getattr(res, 'error', '')} {getattr(res, 'content', '')} {getattr(res, 'data', '')}"
    ok = (not res.ok) and "async value error detail" in blob
    return ok, f"ok={res.ok} error={getattr(res, 'error', None)!r} content={getattr(res, 'content', None)!r}"


def c9_permission_neighbours():
    return False, ("canonical policy service / approval-and-replay workflow are not available in this "
                   "environment (no PostgreSQL or policy service, no model-backed approval turn)")


def main():
    if IMPORT_ERROR is not None:
        emit("c0", "openminion tool API is importable", False, IMPORT_ERROR, False, "here")
        print("DONE")
        return
    check("c0", "brain adapter exposes the ordinary brain tool-call entry point", c0_inventory)
    check("c1", "brain caller resolves an async @tool handler to its output (executed once, args kept)",
          c1_brain_async_resolved, bug_specific=True)
    check("c2", "brain caller resolves an async @tool handler inside an existing event loop",
          c2_brain_existing_loop, bug_specific=True)
    check("c3", "brain caller keeps synchronous handler behaviour unchanged",
          c3_brain_sync_neighbour)
    check("c4", "interrupting the brain caller's await runs the async handler's finally cleanup",
          c4_brain_cancellation_finally, bug_specific=True)
    check("c5", "ToolRuntimeError from an async handler keeps its brain-caller error outcome",
          c5_brain_tool_runtime_error, bug_specific=True)
    check("c6", "a normal failure from an async handler keeps its brain-caller error outcome",
          c6_brain_normal_failure, bug_specific=True)
    check("c7", "shared tool-execution path resolves an async @tool handler (neighbour unchanged)",
          c7_shared_path_async)
    check("c8", "shared tool-execution path keeps its normal-failure outcome for an async handler",
          c8_shared_path_error_neighbour)
    check("c9", "permission and approval/replay neighbours of the tool path are unchanged",
          c9_permission_neighbours, scope="env-missing")
    print("DONE")


main()
