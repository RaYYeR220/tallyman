#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #602.

Contract exercised (from the maintainer acceptance note):
  * a provider answer cut off by the token limit (finish_reason=length) or stopped by a
    safety filter (finish_reason=content_filter) must be distinguishable from a completed
    turn and must retain the provider's reason;
  * the canonical termination vocabulary must gain a truncated/filtered value while keeping
    the pre-existing error/tool/stop values;
  * the public StepOutput schema must keep its existing contract;
  * an ordinary completed turn must still be reported as an ordinary stop.

R_PREV=0.1.22 (negative control) / R_FIX=0.1.23 (first release containing the fix).
The script is self-contained and only talks to the local scripted OpenAI-compatible stub.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

# ---------------------------------------------------------------- scripted provider plumbing
SHAPE_MARKERS = {
    "PROBESHAPE_flat": "flat",
    "PROBESHAPE_body": "body",
    "PROBESHAPE_wrapped": "wrapped",
}
TURN_MARKERS = {
    "PROBE_TRUNC": "trunc",
    "PROBE_FILTER": "filter",
    "PROBE_NORMAL": "normal",
    "PROBE_EMPTY": "empty",
}
TURN_PAYLOAD = {
    "trunc": ("PROBE_PARTIAL_ANSWER", "length"),
    "filter": ("PROBE_FILTERED_ANSWER", "content_filter"),
    "normal": ("PROBE_NORMAL_ANSWER", "stop"),
    "empty": ("", "length"),
}
TURN_PROMPT = {
    "trunc": "PROBE_TRUNC give a brief answer",
    "filter": "PROBE_FILTER give a brief answer",
    "normal": "PROBE_NORMAL give a brief answer",
    "empty": "PROBE_EMPTY give a brief answer",
}
STATE = {"mode": "normal", "form": None}
TURN_CACHE: dict[str, object] = {}


def _reply_payload(content: str, finish_reason: str):
    form = STATE.get("form") or "flat"
    if form == "body":
        return {
            "id": "chatcmpl-probe",
            "object": "chat.completion",
            "created": 0,
            "model": "scripted-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
        }
    if form == "wrapped":
        return {"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}
    return {"role": "assistant", "content": content, "finish_reason": finish_reason}


def reply_fn(request_body):
    """Callable reply for the scripted provider: discovery shapes and per-turn payloads."""
    try:
        blob = json.dumps(request_body)
    except Exception:
        blob = str(request_body)
    for marker, form in SHAPE_MARKERS.items():
        if marker in blob:
            STATE["form"] = form
            return _reply_payload("PROBE_DISCOVERY_CONTENT", "length")
    for marker, mode in TURN_MARKERS.items():
        if marker in blob:
            STATE["mode"] = mode
            content, reason = TURN_PAYLOAD[mode]
            return _reply_payload(content, reason)
    content, reason = TURN_PAYLOAD[STATE["mode"]]
    return _reply_payload(content, reason)


# ---------------------------------------------------------------- helpers
def emit(cid, claim, ok, observed, bug_specific, scope):
    rec = {
        "id": cid,
        "claim": claim,
        "pass": bool(ok),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(rec, ensure_ascii=False), flush=True)


def check(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as exc:  # noqa: BLE001
        ok, obs = False, "{}: {}".format(type(exc).__name__, exc)
    emit(cid, claim, ok, obs, bug_specific, scope)


def _flatten(obj, prefix="", out=None, depth=0):
    if out is None:
        out = []
    if depth > 7:
        return out
    if obj is None or isinstance(obj, (str, int, float, bool)):
        out.append((prefix, obj))
        return out
    if isinstance(obj, dict):
        for k, v in list(obj.items())[:80]:
            _flatten(v, "{}.{}".format(prefix, k) if prefix else str(k), out, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        for i, v in enumerate(list(obj)[:30]):
            _flatten(v, "{}[{}]".format(prefix, i), out, depth + 1)
        return out
    if hasattr(obj, "model_dump"):
        try:
            return _flatten(obj.model_dump(), prefix, out, depth + 1)
        except Exception:
            pass
    if hasattr(obj, "_asdict"):
        try:
            return _flatten(obj._asdict(), prefix, out, depth + 1)
        except Exception:
            pass
    slots = getattr(type(obj), "__slots__", None)
    if slots:
        names = slots if isinstance(slots, (list, tuple)) else [slots]
        data = {s: getattr(obj, s) for s in names if hasattr(obj, s)}
        if data:
            return _flatten(data, prefix, out, depth + 1)
    if hasattr(obj, "__dict__"):
        try:
            data = {k: v for k, v in vars(obj).items() if not k.startswith("_")}
            if data:
                return _flatten(data, prefix, out, depth + 1)
        except Exception:
            pass
    out.append((prefix, str(obj)))
    return out


REASON_PATH = re.compile(
    r"(finish_reason|termination_reason|stop_reason|provider_reason|finish)", re.I
)


def _reason_items(items):
    return [(p, v) for p, v in items if isinstance(v, str) and REASON_PATH.search(p)]


def _search(items, tokens):
    hits = []
    for p, v in items:
        if isinstance(v, str):
            low = v.lower()
            for tok in tokens:
                if tok in low:
                    hits.append((p, v))
                    break
    return hits


def _maybe_await(res):
    if inspect.isawaitable(res):
        try:
            return asyncio.run(res)
        except Exception as exc:  # noqa: BLE001
            return exc
    return res


def _parse_json_blob(text):
    text = text or ""
    try:
        return json.loads(text)
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None
    return None


# ---------------------------------------------------------------- provider discovery
def _http_chat(url, prompt):
    body = {"model": "scripted-model", "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode()


def discover_form(base_url):
    base = (base_url or "").rstrip("/")
    urls = []
    for u in (base, base + "/chat/completions", base + "/v1/chat/completions"):
        if u and u not in urls:
            urls.append(u)
    notes = []
    for url in urls:
        for marker, form in SHAPE_MARKERS.items():
            try:
                raw = _http_chat(url, marker)
            except urllib.error.HTTPError as exc:
                notes.append("{}:{}:HTTP{}".format(url, form, exc.code))
                continue
            except Exception as exc:  # noqa: BLE001
                notes.append("{}:{}:{}".format(url, form, type(exc).__name__))
                continue
            try:
                parsed = json.loads(raw)
            except Exception:
                notes.append("{}:{}:unparsable".format(url, form))
                continue
            reason = None
            try:
                reason = parsed["choices"][0].get("finish_reason")
            except Exception:
                pass
            notes.append("{}:{}:fr={}".format(url, form, reason))
            if reason == "length":
                STATE["form"] = form
                return form, url, notes
    return None, None, notes


# ---------------------------------------------------------------- turn execution
def run_turn(prompt, timeout_seconds=90):
    errors = []
    import openminion

    agent_cls = getattr(openminion, "Agent", None)
    if agent_cls is not None:
        agent = None
        for kwargs in ({"config_path": CFG}, {"config_path": CFG, "timeout_seconds": timeout_seconds}, {"config": CFG}):
            try:
                agent = agent_cls(**kwargs)
                break
            except TypeError as exc:
                errors.append("Agent({}):TypeError {}".format(list(kwargs), exc))
            except Exception as exc:  # noqa: BLE001
                errors.append("Agent({}):{} {}".format(list(kwargs), type(exc).__name__, exc))
                break
        if agent is None:
            try:
                agent = agent_cls(CFG)
            except Exception as exc:  # noqa: BLE001
                errors.append("Agent(positional):{} {}".format(type(exc).__name__, exc))
        if agent is not None:
            for name in ("run", "run_turn", "turn", "execute", "send", "ask", "chat", "invoke", "run_once"):
                fn = getattr(agent, name, None)
                if not callable(fn):
                    continue
                for kw in ({"timeout_seconds": timeout_seconds}, {}):
                    try:
                        return _maybe_await(fn(prompt, **kw)), errors
                    except TypeError as exc:
                        errors.append("Agent.{}({}):TypeError {}".format(name, list(kw), exc))
                    except Exception as exc:  # noqa: BLE001
                        errors.append("Agent.{}:{} {}".format(name, type(exc).__name__, exc))
                        return exc, errors

    try:
        from openminion.api import APIRuntime

        runtime = APIRuntime.from_config_path(CFG)
    except Exception as exc:  # noqa: BLE001
        errors.append("APIRuntime:{} {}".format(type(exc).__name__, exc))
        runtime = None
    if runtime is not None:
        for name in ("run", "run_turn", "turn", "execute", "submit"):
            fn = getattr(runtime, name, None)
            if not callable(fn):
                continue
            for kw in ({"timeout_seconds": timeout_seconds}, {}):
                try:
                    return _maybe_await(fn(prompt, **kw)), errors
                except TypeError as exc:
                    errors.append("APIRuntime.{}({}):TypeError {}".format(name, list(kw), exc))
                except Exception as exc:  # noqa: BLE001
                    errors.append("APIRuntime.{}:{} {}".format(name, type(exc).__name__, exc))
                    return exc, errors

    env = dict(os.environ)
    env["OPENMINION_CONFIG"] = CFG
    env["OPENMINION_CONFIG_PATH"] = CFG
    for cmd in (
        [sys.executable, "-m", "openminion", "run", "--json", prompt],
        [sys.executable, "-m", "openminion", "run", "--config", CFG, "--json", prompt],
    ):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds, env=env)
        except Exception as exc:  # noqa: BLE001
            errors.append("CLI:{} {}".format(type(exc).__name__, exc))
            continue
        payload = _parse_json_blob(proc.stdout)
        if payload is not None:
            return payload, errors
        errors.append("CLI rc={} no-json: {}".format(proc.returncode, (proc.stderr or proc.stdout)[:120]))
    return RuntimeError("no usable turn API: " + " | ".join(errors[:5])), errors


def get_turn(mode):
    if mode in TURN_CACHE:
        return TURN_CACHE[mode]
    STATE["mode"] = mode
    res, errors = run_turn(TURN_PROMPT[mode])
    TURN_CACHE[mode] = (res, errors)
    return TURN_CACHE[mode]


# ---------------------------------------------------------------- checks
def check_c0():
    import importlib.metadata as md

    try:
        version = md.version("openminion")
    except Exception as exc:  # noqa: BLE001
        version = "unknown ({})".format(exc)
    import openminion

    loc = os.path.dirname(openminion.__file__)
    return True, "installed openminion=={} at {}".format(version, loc)


def check_c1():
    res, errors = get_turn("trunc")
    if isinstance(res, BaseException):
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    items = _flatten(res)
    reasons = _reason_items(items)
    if not reasons:
        return False, "no finish/termination field in turn outcome; keys=" + "; ".join(p for p, _ in items[:10])
    normal = {"stop", "model_final"}
    distinct = [(p, v) for p, v in reasons if v.strip().lower() not in normal]
    obs = "; ".join("{}={}".format(p, v) for p, v in reasons)[:250]
    if not distinct:
        obs = "ALL reason fields are normal-stop values: " + obs
    else:
        obs = "non-normal reason field(s) present: " + obs
    return bool(distinct), obs


def check_c2():
    res, errors = get_turn("trunc")
    if isinstance(res, BaseException):
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = _search(_flatten(res), ("length",))
    if hits:
        return True, "provider reason 'length' retained at " + "; ".join("{}={}".format(p, v) for p, v in hits[:3])[:200]
    return False, "provider reason 'length' absent from turn outcome; keys=" + "; ".join(p for p, _ in _flatten(res)[:12])


def check_c3():
    res, errors = get_turn("filter")
    if isinstance(res, BaseException):
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    items = _flatten(res)
    reasons = _reason_items(items)
    if not reasons:
        return False, "no finish/termination field in turn outcome; keys=" + "; ".join(p for p, _ in items[:10])
    normal = {"stop", "model_final"}
    distinct = [(p, v) for p, v in reasons if v.strip().lower() not in normal]
    obs = "; ".join("{}={}".format(p, v) for p, v in reasons)[:250]
    if not distinct:
        obs = "ALL reason fields are normal-stop values: " + obs
    else:
        obs = "non-normal reason field(s) present: " + obs
    return bool(distinct), obs


def check_c4():
    res, errors = get_turn("filter")
    if isinstance(res, BaseException):
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = _search(_flatten(res), ("content_filter",))
    if hits:
        return True, "provider reason 'content_filter' retained at " + "; ".join("{}={}".format(p, v) for p, v in hits[:3])[:200]
    return False, "provider reason 'content_filter' absent; keys=" + "; ".join(p for p, _ in _flatten(res)[:12])


def check_c5():
    from openminion.services.agent.constants import TERMINATION_REASON_VALUES

    vals = sorted(TERMINATION_REASON_VALUES)
    tokens = ("truncat", "filter", "length", "partial", "incomplete")
    hits = [v for v in vals if any(t in v.lower() for t in tokens)]
    return bool(hits), "TRUNC/FILTER_VALUES={} ALL={}".format(hits, vals)


def check_c6():
    from openminion.services.agent.constants import TERMINATION_REASON_VALUES

    vals = set(TERMINATION_REASON_VALUES)
    missing = sorted({"stop", "tool_calls", "error"} - vals)
    return not missing, "missing pre-existing values: {}; vocabulary size={}".format(missing, len(vals))


def check_c7():
    res, errors = get_turn("normal")
    if isinstance(res, BaseException):
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    reasons = _reason_items(_flatten(res))
    vals = [v.strip().lower() for _, v in reasons]
    ok = "stop" in vals
    return ok, "normal turn reason fields: " + "; ".join("{}={}".format(p, v) for p, v in reasons)[:230]


def check_c8():
    from openminion.modules.brain.schemas import StepOutput

    fields = StepOutput.model_fields
    sig = ", ".join(
        "{}:{}".format(n, "req" if f.is_required() else "opt") for n, f in list(fields.items())
    )
    json.dumps(StepOutput.model_json_schema())
    return True, "StepOutput fields({}): {}".format(len(fields), sig)


def check_c9():
    res, errors = get_turn("trunc")
    if isinstance(res, BaseException):
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = _search(_flatten(res), ("probe_partial_answer",))
    if hits:
        return True, "provider partial answer preserved at " + "; ".join(p for p, _ in hits[:3])
    return False, "provider partial answer text missing from turn outcome"


def check_c10():
    res, errors = get_turn("empty")
    items = _flatten(res)
    blob = " | ".join("{}={}".format(p, v) for p, v in items if v is not None)[:400]
    hits = _search(items, ("length", "truncat"))
    if hits:
        return True, "truncation reason surfaced: " + "; ".join("{}={}".format(p, v) for p, v in hits[:3])[:200]
    return False, "no truncation reason in outcome: " + blob


# ---------------------------------------------------------------- main
CFG = ""
SP = None


def main():
    global CFG, SP
    from scripted_provider import ScriptedProvider, configure_openminion

    SP = ScriptedProvider(reply=reply_fn)
    SP.__enter__()
    try:
        CFG = configure_openminion(SP.base_url)
        form, url, notes = discover_form(SP.base_url)
        STATE["form"] = form or "flat"
        DIAG = "provider form={} url={} notes={}".format(form, url, notes[:4])

        check(
            "c0",
            "The published artifact under test is an identifiable openminion release.",
            check_c0,
            False,
            "here",
        )
        check(
            "c1",
            "A provider answer cut off with finish_reason=length must not be reported as an ordinary stop.",
            check_c1,
            True,
            "provider-scripted",
        )
        check(
            "c2",
            "A truncated turn must retain the provider's finish reason (length) in the turn outcome.",
            check_c2,
            True,
            "provider-scripted",
        )
        check(
            "c3",
            "A provider answer stopped by a safety filter (finish_reason=content_filter) must not be reported as an ordinary stop.",
            check_c3,
            True,
            "provider-scripted",
        )
        check(
            "c4",
            "A safety-filtered turn must retain the provider's finish reason (content_filter) in the turn outcome.",
            check_c4,
            True,
            "provider-scripted",
        )
        check(
            "c5",
            "The canonical termination vocabulary must contain a value denoting truncated or safety-filtered output.",
            check_c5,
            True,
            "here",
        )
        check(
            "c6",
            "The canonical termination vocabulary must keep its pre-existing stop/tool_calls/error values.",
            check_c6,
            False,
            "here",
        )
        check(
            "c7",
            "An ordinary completed provider turn must still be reported as an ordinary stop.",
            check_c7,
            False,
            "provider-scripted",
        )
        check(
            "c8",
            "The public brain StepOutput schema must remain available and structurally intact.",
            check_c8,
            False,
            "here",
        )
        check(
            "c9",
            "The cut-off provider answer text must still be delivered (not dropped or replaced) in the turn outcome.",
            check_c9,
            False,
            "provider-scripted",
        )
        check(
            "c10",
            "An empty provider payload cut off by the token limit must surface its truncation reason instead of only a generic provider/retries message.",
            check_c10,
            True,
            "provider-scripted",
        )
        print("DIAG " + DIAG, flush=True)
    finally:
        try:
            SP.__exit__(None, None, None)
        except Exception:
            pass
    print("DONE", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        emit(
            "cX",
            "The probe must be able to exercise the published package.",
            False,
            "{}: {}".format(type(exc).__name__, exc),
            False,
            "here",
        )
        print("DONE", flush=True)
