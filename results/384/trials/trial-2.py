import inspect
import json
import os
import sys
import tempfile


def _mockenv():
    """Pinned isolation helper: empty HOME/OPENMINION_HOME/OPENMINION_DATA_ROOT."""
    root = tempfile.mkdtemp(prefix="om384_")
    os.environ["HOME"] = root
    os.environ["OPENMINION_HOME"] = os.path.join(root, "home")
    os.environ["OPENMINION_DATA_ROOT"] = os.path.join(root, "data")
    for p in (os.environ["OPENMINION_HOME"], os.environ["OPENMINION_DATA_ROOT"]):
        os.makedirs(p, exist_ok=True)
    os.chdir(root)
    return root


def log(*a):
    print(" ".join(str(x) for x in a), file=sys.stderr, flush=True)


_mockenv()

import openminion
from openminion import tool
from scripted_provider import ScriptedProvider, configure_openminion


class NotJSON:
    pass


@tool(idempotent=True, min_scope="READ_ONLY")
def bad_return() -> str:
    """Returns an object that cannot be JSON-serialized."""
    return NotJSON()


def reply_fn(body):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "bad_return", "arguments": "{}"}}
        ],
    }


log("VER", getattr(openminion, "__version__", "?"), os.path.basename(os.path.dirname(openminion.__file__)))

with ScriptedProvider(reply=reply_fn) as sp:
    cfg = configure_openminion(sp.base_url)
    log("CFGPATH", os.path.basename(str(cfg)))
    with openminion.Agent(config_path=cfg, tools=[bad_return], session_id="disc384") as agent:
        try:
            r = agent.run("call the tool", timeout_seconds=90)
            log("RES", "rs=%r" % getattr(r, "run_state", None),
                "text=%r" % str(getattr(r, "text", ""))[:60])
            log("FIELDS", ",".join([n for n in dir(r) if not n.startswith("_")]))
            for a in ("error", "error_code", "error_message"):
                if hasattr(r, a):
                    log("HASATTR", a, repr(getattr(r, a))[:120])
            log("RAW", json.dumps(getattr(r, "raw", None), default=str)[:260])
        except Exception as e:
            log("RAISED", type(e).__module__ + "." + type(e).__name__, str(e)[:160])
        log("AGM", ",".join([n for n in dir(agent) if not n.startswith("_")]))
    try:
        log("AGRUN", str(inspect.signature(openminion.Agent.run))[:170])
    except Exception as e:
        log("AGRUNERR", repr(e))
    try:
        log("AGINIT", str(inspect.signature(openminion.Agent.__init__))[:170])
    except Exception as e:
        log("AGINITERR", repr(e))

# installed-package source scan (runtime introspection)
pkgdir = os.path.dirname(os.path.abspath(openminion.__file__))
rs, facts = [], []
for dirpath, _dirs, files in os.walk(pkgdir):
    for fn in files:
        if not fn.endswith(".py"):
            continue
        try:
            with open(os.path.join(dirpath, fn), encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    s = line.strip()
                    if "run_state" in s and "fail" in s.lower():
                        rs.append("%s:%d:%s" % (fn, i, s[:70]))
                    if "event_run_facts" in s:
                        facts.append("%s:%d:%s" % (fn, i, s[:70]))
        except Exception:
            pass
log("RSGREP", " ;; ".join(rs[:8])[:420])
log("FACTS", " ;; ".join(facts[:8])[:420])

for mn in ("openminion.api.queries.runs", "openminion.api.queries.sessions"):
    try:
        m = __import__(mn, fromlist=["*"])
        names = [n for n in dir(m)
                 if not n.startswith("_") and callable(getattr(m, n))
                 and getattr(getattr(m, n), "__module__", "") == mn]
        log("APIS", mn.split(".")[-1], ",".join(names)[:190])
    except Exception as e:
        log("APISERR", mn, repr(e)[:120])

try:
    from openminion.api.runtime import APIRuntime
    log("RTM", ",".join([n for n in dir(APIRuntime) if not n.startswith("_")])[:190])
except Exception as e:
    log("RTMERR", repr(e)[:120])

log("RES_END", "done")
print("DONE")
