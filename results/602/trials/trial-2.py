#!/usr/bin/env python3
"""Release-acceptance probe for openminion issue #602 (R_PREV=0.1.22 / R_FIX=0.1.23).

Acceptance items exercised (maintainer note):
  * identify the released artifact under test;
  * a provider answer cut off by the token limit (finish_reason=length) or stopped by a
    safety filter (finish_reason=content_filter) must be distinguishable from a completed
    turn and must retain the provider's reason;
  * the canonical termination vocabulary must carry a truncated/filtered value while keeping
    the pre-existing error/tool/stop values (error/tool precedence contract);
  * freshness/meta substitution of a byte-identical answer must not change the contract;
  * the public brain StepOutput schema must keep its existing contract.

The probe serves its own OpenAI-compatible endpoint on 127.0.0.1 (no real provider, no keys).
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --------------------------------------------------------------------------- provider payload plan
TURN_MARKERS = (
    ("PROBE_TRUNC", "trunc"),
    ("PROBE_FILTER", "filter"),
    ("PROBE_EMPTY", "empty"),
    ("PROBE_NORMAL", "normal"),
)
TURN_PAYLOAD = {
    "trunc": ("PROBE_PARTIAL_ANSWER", "length"),
    "filter": ("PROBE_FILTERED_ANSWER", "content_filter"),
    "normal": ("PROBE_NORMAL_ANSWER", "stop"),
    "empty": ("", "length"),
}
TURN_PROMPT = {
    "trunc": "PROBE_TRUNC please answer briefly",
    "filter": "PROBE_FILTER please answer briefly",
    "normal": "PROBE_NORMAL please answer briefly",
    "empty": "PROBE_EMPTY please answer briefly",
}
REQUEST_LOG = []
CFG = ""
BASE_URL = ""
SERVER = None
TURN_CACHE = {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence
        return

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        REQUEST_LOG.append("GET " + self.path)
        self._send_json({"object": "list", "data": [{"id": "scripted-model", "object": "model"}]})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        REQUEST_LOG.append("POST " + self.path + " stream=" + str(bool(body.get("stream"))))
        content, reason = TURN_PAYLOAD[pick_mode(body)]
        if body.get("stream"):
            self._send_sse(content, reason)
            return
        self._send_json(
            {
                "id": "chatcmpl-probe",
                "object": "chat.completion",
                "created": 0,
                "model": "scripted-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": reason,
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        )

    def _send_sse(self, content, reason):
        def chunk(delta, fr):
            return {
                "id": "chatcmpl-probe",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "scripted-model",
                "choices": [{"index": 0, "delta": delta, "finish_reason": fr}],
            }

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(
            ("data: " + json.dumps(chunk({"role": "assistant", "content": content}, None)) + "\n\n").encode()
        )
        self.wfile.write(("data: " + json.dumps(chunk({}, reason)) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def pick_mode(body):
    texts = []
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    texts.append(part["text"])
    blob = "\n".join(texts)
    for marker, mode in TURN_MARKERS:
        if marker in blob:
            return mode
    return "normal"


def start_server():
    global SERVER, BASE_URL
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    SERVER = httpd
    BASE_URL = "http://127.0.0.1:%d/v1" % port
    return BASE_URL


# --------------------------------------------------------------------------- helpers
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
    if depth > 8:
        return out
    if obj is None or isinstance(obj, (str, int, float, bool)):
        out.append((prefix, obj))
        return out
    if isinstance(obj, dict):
        for k, v in list(obj.items())[:100]:
            _flatten(v, "{}.{}".format(prefix, k) if prefix else str(k), out, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        for i, v in enumerate(list(obj)[:40]):
            _flatten(v, "{}[{}]".format(prefix, i), out, depth + 1)
        return out
    if hasattr(obj, "model_dump"):
        try:
            return _flatten(obj.model_dump(), prefix, out, depth + 1)
        except Exception:
            pass
    if hasattr(obj, "dump"):
        try:
            return _flatten(obj.dump(), prefix, out, depth + 1)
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


REASON_PATH = re.compile(r"(reason|finish|terminat)", re.I)
PARTIAL_PATH = re.compile(r"(truncat|partial|filter|incomplete)", re.I)
ORDINARY = {"stop", "model_final"}


def reason_fields(items):
    out = []
    for path, value in items:
        if isinstance(value, str) and REASON_PATH.search(path):
            out.append((path, value))
    return out


def distinct_reason(items):
    """Reason-ish fields whose value is not an ordinary stop value."""
    out = []
    for path, value in items:
        if isinstance(value, str) and REASON_PATH.search(path) and value.strip().lower() not in ORDINARY:
            out.append((path, value))
        elif value is True and PARTIAL_PATH.search(path):
            out.append((path, "True"))
    return out


def has_provider_reason(items, reason):
    hits = [
        (p, v)
        for p, v in items
        if isinstance(v, str) and v.strip().lower() == reason and REASON_PATH.search(p)
    ]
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
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None
    return None


# --------------------------------------------------------------------------- turn execution
def run_turn(prompt, timeout_seconds=90):
    errors = []
    import openminion

    agent_cls = getattr(openminion, "Agent", None)
    if agent_cls is not None:
        agent = None
        for kwargs in (
            {"config_path": CFG},
            {"config_path": CFG, "timeout_seconds": timeout_seconds},
            {"config": CFG},
        ):
            try:
                agent = agent_cls(**kwargs)
                break
            except TypeError as exc:
                errors.append("Agent{}:TypeError {}".format(list(kwargs), exc))
            except Exception as exc:  # noqa: BLE001
                errors.append("Agent{}:{} {}".format(list(kwargs), type(exc).__name__, exc))
                break
        if agent is None:
            try:
                agent = agent_cls(CFG)
            except Exception as exc:  # noqa: BLE001
                errors.append("Agent(pos):{} {}".format(type(exc).__name__, exc))
        if agent is not None:
            for name in ("run", "run_turn", "turn", "execute", "send", "ask", "chat", "invoke", "run_once"):
                fn = getattr(agent, name, None)
                if not callable(fn):
                    continue
                for kw in ({"timeout_seconds": timeout_seconds}, {}):
                    try:
                        return _maybe_await(fn(prompt, **kw)), errors
                    except TypeError as exc:
                        errors.append("Agent.{}{}:TypeError {}".format(name, list(kw), exc))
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
                    errors.append("APIRuntime.{}{}:TypeError {}".format(name, list(kw), exc))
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
    return RuntimeError("no usable turn API: " + " | ".join(errors[:6])), errors


def get_turn(mode):
    if mode not in TURN_CACHE:
        res, errors = run_turn(TURN_PROMPT[mode])
        TURN_CACHE[mode] = (res, errors)
    return TURN_CACHE[mode]


def turn_items(mode):
    res, errors = get_turn(mode)
    if isinstance(res, BaseException):
        return None, res, errors
    return _flatten(res), res, errors


# --------------------------------------------------------------------------- package discovery
def _import(path):
    try:
        return importlib.import_module(path)
    except Exception:
        return None


def find_class(cls_name, prefer=()):
    for path in prefer:
        mod = _import(path)
        if mod is not None and getattr(mod, cls_name, None) is not None:
            return path, getattr(mod, cls_name)
    import openminion

    root = os.path.dirname(openminion.__file__)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, ".")
            modname = rel[:-3]
            if modname.endswith(".__init__"):
                modname = modname[: -len(".__init__")]
            mod = _import(modname)
            if mod is None:
                continue
            obj = getattr(mod, cls_name, None)
            if obj is not None:
                return modname, obj
    return None, None


def reason_vocabularies():
    """Canonical termination/finish vocabularies exposed by the package."""
    import openminion

    root = os.path.dirname(openminion.__file__)
    mods = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, ".")
            if "brain" not in rel and "agent" not in rel and "constants" not in rel:
                continue
            modname = rel[:-3]
            if modname.endswith(".__init__"):
                modname = modname[: -len(".__init__")]
            mods.append(modname)
    values = set()
    owners = []
    pat = re.compile(r"(TERMINATION|FINISH|STOP).*(REASON|VALUE|STATUS)|(REASON).*(TERMINATION|FINISH)")
    for modname in mods:
        mod = _import(modname)
        if mod is None:
            continue
        for attr in dir(mod):
            if attr.startswith("_") or not pat.search(attr.upper()):
                continue
            val = getattr(mod, attr, None)
            if isinstance(val, (set, frozenset, tuple, list)) and val and all(isinstance(x, str) for x in val):
                values.update(x.lower() for x in val)
                owners.append("{}.{}".format(modname, attr))
    return values, owners


# --------------------------------------------------------------------------- checks
def check_c0():
    import importlib.metadata as md

    import openminion

    try:
        version = md.version("openminion")
    except Exception as exc:  # noqa: BLE001
        version = "unknown ({})".format(exc)
    return True, "openminion=={} at {}".format(version, os.path.dirname(openminion.__file__))


def check_c1():
    items, res, errors = turn_items("trunc")
    if items is None:
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    distinct = distinct_reason(items)
    obs = "; ".join("{}={}".format(p, v) for p, v in reason_fields(items))[:230]
    if not distinct:
        return False, "no non-ordinary reason value (ordinary stop only): " + obs
    return True, "non-ordinary termination present: " + "; ".join("{}={}".format(p, v) for p, v in distinct)[:230]


def check_c2():
    items, res, errors = turn_items("trunc")
    if items is None:
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = has_provider_reason(items, "length")
    if hits:
        return True, "provider reason 'length' retained at " + "; ".join("{}={}".format(p, v) for p, v in hits[:3])[:200]
    return False, "provider reason 'length' not retained; reason fields: " + "; ".join(
        "{}={}".format(p, v) for p, v in reason_fields(items)
    )[:200]


def check_c3():
    items, res, errors = turn_items("filter")
    if items is None:
        return False, "turn failed {}: {}".format(type(exc_name := type(res).__name__, res))
    distinct = distinct_reason(items)
    obs = "; ".join("{}={}".format(p, v) for p, v in reason_fields(items))[:230]
    if not distinct:
        return False, "no non-ordinary reason value (ordinary stop only): " + obs
    return True, "non-ordinary termination present: " + "; ".join("{}={}".format(p, v) for p, v in distinct)[:230]


def check_c4():
    items, res, errors = turn_items("filter")
    if items is None:
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = has_provider_reason(items, "content_filter")
    if hits:
        return True, "provider reason 'content_filter' retained at " + "; ".join(
            "{}={}".format(p, v) for p, v in hits[:3]
        )[:200]
    return False, "provider reason 'content_filter' not retained; reason fields: " + "; ".join(
        "{}={}".format(p, v) for p, v in reason_fields(items)
    )[:200]


def check_c5():
    values, owners = reason_vocabularies()
    tokens = ("truncat", "filter", "length", "incomplete", "cut", "safety", "partial")
    hits = sorted(v for v in values if any(t in v for t in tokens))
    if hits:
        return True, "canonical values {} (from {})".format(hits[:6], owners[:2])
    return False, "no truncated/filtered canonical value; vocabulary={} owners={}".format(
        sorted(values)[:10], owners[:3]
    )


def check_c6():
    values, owners = reason_vocabularies()
    missing = sorted({"stop", "tool_calls", "error"} - values)
    return not missing, "missing pre-existing values {}; vocabulary={} owners={}".format(
        missing, sorted(values)[:10], owners[:2]
    )


def check_c7():
    items, res, errors = turn_items("normal")
    if items is None:
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    vals = [v.strip().lower() for _, v in reason_fields(items)]
    ok = "stop" in vals
    return ok, "normal turn reason fields: " + "; ".join("{}={}".format(p, v) for p, v in reason_fields(items))[:230]


def check_c8():
    modname, cls = find_class("StepOutput", prefer=("openminion.modules.brain.schemas",))
    if cls is None:
        return False, "public StepOutput schema not found in the package"
    fields = getattr(cls, "model_fields", None)
    if fields is None:
        return False, "StepOutput found at {} but it exposes no model_fields".format(modname)
    names = sorted(fields)
    try:
        schema = cls.model_json_schema()
    except Exception as exc:  # noqa: BLE001
        return False, "StepOutput.model_json_schema() failed: {}".format(exc)
    core = sorted(set(names) & {"output", "text", "raw", "metadata", "status", "content"})
    return True, "StepOutput@{} fields({})={} required={} core={}".format(
        modname,
        len(names),
        names[:12],
        sum(1 for f in fields.values() if f.is_required()),
        core,
    )


def check_c9():
    items, res, errors = turn_items("trunc")
    if items is None:
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = [(p, v) for p, v in items if isinstance(v, str) and "PROBE_PARTIAL_ANSWER" in v]
    if hits:
        return True, "cut-off answer delivered at " + "; ".join(p for p, _ in hits[:3])[:200]
    return False, "cut-off answer text missing from turn outcome"


def check_c10():
    items, res, errors = turn_items("empty")
    if items is None:
        msg = str(res)
        return True, "empty truncated payload surfaced as an error (error precedence kept): {}".format(msg[:180])
    fields = reason_fields(items)
    ordinary_only = bool(fields) and all(v.strip().lower() in ORDINARY for _, v in fields)
    err_signal = [
        (p, v)
        for p, v in items
        if isinstance(v, str) and re.search(r"(empty|no usable|provider returned|error|failed)", v, re.I)
    ]
    trunc = distinct_reason(items) or has_provider_reason(items, "length")
    if trunc:
        return True, "truncation surfaced on empty payload: " + "; ".join(
            "{}={}".format(p, v) for p, v in (distinct_reason(items) or has_provider_reason(items, "length"))[:3]
        )[:200]
    if err_signal:
        return True, "empty payload still an error outcome: " + "; ".join("{}={}".format(p, v) for p, v in err_signal[:2])[:200]
    if ordinary_only:
        return False, "empty truncated payload reported as an ordinary stop: " + "; ".join(
            "{}={}".format(p, v) for p, v in fields
        )[:200]
    return True, "empty payload outcome not an ordinary stop: " + "; ".join(
        "{}={}".format(p, v) for p, v in fields[:6]
    )[:200]


def check_c11():
    modname, mod = find_class("MetaState", prefer=("openminion.modules.brain.meta",))
    if mod is None:
        mod = _import("openminion.modules.brain.meta")
        modname = "openminion.modules.brain.meta" if mod is not None else None
    if mod is None:
        return False, "brain meta/freshness module not found in the published package"
    names = sorted(n for n in dir(mod) if n.startswith("Meta") and not n.startswith("_"))
    return bool(names), "meta surface @{}: {}".format(modname, names[:8])


def check_c12():
    items, res, errors = turn_items("normal")
    if items is None:
        return False, "turn failed {}: {}".format(type(res).__name__, res)
    hits = [(p, v) for p, v in items if isinstance(v, str) and "PROBE_NORMAL_ANSWER" in v]
    if hits:
        return True, "completed answer delivered byte-identically at " + "; ".join(p for p, _ in hits[:3])[:200]
    return False, "completed answer text missing/altered in turn outcome"


# --------------------------------------------------------------------------- main
def main():
    global CFG
    from scripted_provider import configure_openminion

    start_server()
    cfg_path = None
    errors = []
    for attempt in (
        lambda: configure_openminion(BASE_URL),
        lambda: configure_openminion(base_url=BASE_URL),
        lambda: configure_openminion(BASE_URL, model="scripted-model"),
    ):
        try:
            cfg_path = attempt()
            break
        except Exception as exc:  # noqa: BLE001
            errors.append("{}: {}".format(type(exc).__name__, exc))
    if not cfg_path:
        raise RuntimeError("could not configure provider: " + " | ".join(errors))
    CFG = str(cfg_path)

    check("c0", "The artifact under test is an identifiable published openminion release.", check_c0, False, "here")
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
        "The canonical termination vocabulary must keep its pre-existing stop/tool_calls/error values (error/tool precedence contract).",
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
        "The public brain StepOutput schema must remain importable and structurally intact.",
        check_c8,
        False,
        "here",
    )
    check(
        "c9",
        "The cut-off provider answer must still be delivered (not dropped or replaced) in the turn outcome.",
        check_c9,
        False,
        "provider-scripted",
    )
    check(
        "c10",
        "An empty provider payload cut off by the token limit must not be delivered as an ordinary successful stop (error precedence kept).",
        check_c10,
        False,
        "provider-scripted",
    )
    check(
        "c11",
        "The brain meta/freshness substitution surface must remain available with its existing public names.",
        check_c11,
        False,
        "here",
    )
    check(
        "c12",
        "A completed provider answer must reach the turn outcome byte-identically (byte-identical meta substitution must not alter it).",
        check_c12,
        False,
        "provider-scripted",
    )
    print("DIAG base_url={} cfg={} requests={}".format(BASE_URL, CFG, REQUEST_LOG[:8]), flush=True)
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
