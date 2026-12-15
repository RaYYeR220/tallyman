#!/usr/bin/env python3
"""Diagnostic trial: learn the R_FIX brain-caller await mechanism + deadline surface,
and measure the error-envelope neighbours (c5/c6) that were off-screen in trial 1."""
from __future__ import annotations

import asyncio
import dataclasses
import importlib
import inspect
import json
import os
import time


def emit(cid, claim, ok, observed, bug_specific, scope):
    print("CHECK " + json.dumps({
        "id": cid, "claim": claim, "pass": bool(ok),
        "observed": str(observed)[:300], "bug_specific": bool(bug_specific), "scope": scope,
    }, ensure_ascii=False), flush=True)


def run(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, observed = fn()
    except BaseException as exc:  # noqa: BLE001
        emit(cid, claim, False, f"{type(exc).__name__}: {exc}", bug_specific, scope)
        return
    emit(cid, claim, ok, observed, bug_specific, scope)


from openminion.modules.tool.base import ToolExecutionContext
from openminion.modules.tool.errors import ToolRuntimeError
from openminion.modules.tool.framework import ToolFamilySpec, derive_tool_specs
from openminion.modules.tool.registry import ToolRegistry
from openminion.tools import tool
import openminion

PKG = os.path.dirname(os.path.abspath(openminion.__file__))
CALLS = []


@tool(name="verify.async_runtime_error", idempotent=True)
async def async_runtime_error(a: int, /) -> int:
    CALLS.append(("async_runtime_error", a))
    raise ToolRuntimeError("async runtime error detail")


@tool(name="verify.async_value_error", idempotent=True)
async def async_value_error(a: int, /) -> int:
    CALLS.append(("async_value_error", a))
    raise ValueError("async value error detail")


@tool(name="verify.add_async", idempotent=True)
async def add_async(a: int, b: int, /) -> int:
    CALLS.append(("add_async", a, b))
    return a + b


def _brain_results():
    return importlib.import_module("openminion.modules.brain.adapters.tool.results")


def _brain_call(decl, args, ctx=None):
    br = _brain_results()
    fn = getattr(br, "run_tool_spec")
    sig = inspect.signature(fn, eval_str=True)
    params = sig.parameters
    specs = list(derive_tool_specs(ToolFamilySpec(module_id="verify", tools=(decl,))))
    name = getattr(decl, "name", "") or ""
    spec = next((s for s in specs if getattr(s, "name", "") == name), specs[0] if specs else None)
    if spec is None:
        raise LookupError("no spec")
    ctx_cls = params["context"].annotation
    if ctx is None:
        ctx = ctx_cls()
    kwargs = {
        "spec": spec, "validated_args": dict(args), "context": ctx,
        "start_time": time.monotonic(), "background_write_authorized": True, "tool_name": name,
    }
    kwargs = {k: v for k, v in kwargs.items() if k in params}
    return fn(**kwargs)


def _text(obj):
    try:
        return json.dumps(obj, default=repr)
    except Exception:
        return repr(obj)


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


def d1_context():
    br = _brain_results()
    sig = inspect.signature(br.run_tool_spec, eval_str=True)
    ctx_cls = sig.parameters["context"].annotation
    try:
        ctor = list(inspect.signature(ctx_cls.__init__).parameters)
    except Exception as exc:
        ctor = f"sigfail:{exc}"
    fields = list(getattr(ctx_cls, "__dataclass_fields__", {}).keys())
    try:
        inst = ctx_cls()
        attrs = sorted(vars(inst).keys())
        vals = {k: repr(v)[:40] for k, v in list(vars(inst).items())[:6]}
    except Exception as exc:
        attrs, vals = f"ctorfail:{exc}", {}
    return True, f"{ctx_cls.__module__}.{ctx_cls.__name__} ctor={ctor} fields={fields} attrs={attrs} vals={vals}"


def d2_brain_await_lines():
    br = _brain_results()
    src = inspect.getsource(br).splitlines()
    hits = [f"{i}:{l.strip()}" for i, l in enumerate(src, 1)
            if any(k in l for k in ("await", "iscoroutine", "isawaitable", "asyncio", "loop",
                                    "timeout", "cancel", "deadline", "def run_tool_spec"))]
    return True, " || ".join(hits)[:300]


def d3_package_await_sites():
    hits = []
    for root, dirs, files in os.walk(PKG):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, PKG).replace(os.sep, "/")
            try:
                lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
            except Exception:
                continue
            for i, l in enumerate(lines, 1):
                if ("iscoroutine" in l or "isawaitable" in l or "run_coroutine" in l
                        or "resolve_awaitable" in l):
                    hits.append(f"{rel}:{i}:{l.strip()[:70]}")
    return True, " || ".join(hits)[:300]


def d4_helper_sources():
    out = []
    for rel in ("services/runtime/ingress/timing.py", "modules/tool/runtime/registry_toolspec.py"):
        p = os.path.join(PKG, rel.replace("/", os.sep))
        if not os.path.exists(p):
            out.append(rel + " MISSING")
            continue
        lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
        sel = []
        for i, l in enumerate(lines, 1):
            s = l.strip()
            if rel.endswith("timing.py"):
                if s.startswith(("def ", "async def ", "return ", "from ", "import ")):
                    sel.append(f"{i}:{s}")
            else:
                if 300 <= i <= 345:
                    sel.append(f"{i}:{s}")
        out.append(rel + " >> " + " | ".join(sel))
    return True, " || ".join(out)[:300]


def c5_tool_runtime_error():
    CALLS.clear()
    out = _brain_call(async_runtime_error.tool_decl, {"a": 1})
    text = _text(out)
    return ("async runtime error detail" in text and not _has_awaitable(out),
            f"calls={CALLS} detail={'async runtime error detail' in text} "
            f"awaitable={_has_awaitable(out)} text={text[:160]}")


def c6_normal_failure():
    CALLS.clear()
    out = _brain_call(async_value_error.tool_decl, {"a": 1})
    text = _text(out)
    return ("async value error detail" in text and not _has_awaitable(out),
            f"calls={CALLS} detail={'async value error detail' in text} "
            f"awaitable={_has_awaitable(out)} text={text[:160]}")


def main():
    run("d1", "RuntimeContext construction surface for the brain tool caller", d1_context)
    run("d2", "brain adapter await/deadline lines", d2_brain_await_lines)
    run("d3", "package-wide coroutine-awaiting sites", d3_package_await_sites)
    run("d4", "await helper sources", d4_helper_sources)
    run("c5", "ToolRuntimeError from an async handler keeps its brain-caller error outcome",
        c5_tool_runtime_error, bug_specific=True)
    run("c6", "a normal failure from an async handler keeps its brain-caller error outcome",
        c6_normal_failure, bug_specific=True)
    print("DONE")


main()
