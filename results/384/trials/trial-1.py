import json
import inspect
import os
import sys
import tempfile
import traceback


def _mockenv():
    """Pinned helper: isolate HOME/OPENMINION_HOME/OPENMINION_DATA_ROOT in a temp dir."""
    root = tempfile.mkdtemp(prefix="om_probe_")
    os.environ["HOME"] = root
    os.environ["OPENMINION_HOME"] = os.path.join(root, "home")
    os.environ["OPENMINION_DATA_ROOT"] = os.path.join(root, "data")
    for d in (os.environ["OPENMINION_HOME"], os.environ["OPENMINION_DATA_ROOT"]):
        os.makedirs(d, exist_ok=True)
    os.chdir(root)
    return root


def p(*a):
    print(*a, file=sys.stderr, flush=True)


_mockenv()

import openminion

p("VERSION", getattr(openminion, "__version__", "none"))
p("EXPORTS", sorted(n for n in dir(openminion) if not n.startswith("_")))

mods = [
    "openminion.api",
    "openminion.api.agent",
    "openminion.api.runtime",
    "openminion.api.queries",
    "openminion.api.queries.runs",
    "openminion.api.queries.sessions",
    "openminion.modules.tool.registry",
    "openminion.api.responses",
    "openminion.api.core",
]
for mn in mods:
    try:
        m = __import__(mn, fromlist=["*"])
        names = [n for n in dir(m) if not n.startswith("_")]
        p("MOD", mn, names)
        for n in names:
            o = getattr(m, n)
            if callable(o):
                try:
                    p("   SIG", mn, n, str(inspect.signature(o))[:220])
                except Exception:
                    p("   SIG?", mn, n)
    except Exception as e:
        p("MODERR", mn, repr(e))

tool = None
for path in [("openminion", "tool"), ("openminion.modules.tool.registry", "tool")]:
    try:
        mod = __import__(path[0], fromlist=["*"])
        cand = getattr(mod, path[1], None)
        if callable(cand):
            tool = cand
            p("TOOL DECORATOR", path, cand, str(inspect.signature(cand))[:300])
            break
    except Exception as e:
        p("TOOLERR", path, repr(e))

from scripted_provider import ScriptedProvider, configure_openminion


def reply_fn(body):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "bad_return", "arguments": "{}"}}
        ],
    }


class NotJSON:
    pass


@tool(idempotent=True, min_scope="READ_ONLY")
def bad_return() -> str:
    """Returns an object that cannot be JSON-serialized."""
    return NotJSON()


sp = ScriptedProvider(reply=reply_fn)
cfg = configure_openminion(sp.base_url)
p("CFG", cfg)
p("AGENT SIG", str(inspect.signature(openminion.Agent))[:400])
p("AGENT METHODS", [n for n in dir(openminion.Agent) if not n.startswith("_")])
try:
    p("RUN SIG", str(inspect.signature(openminion.Agent.run))[:400])
except Exception as e:
    p("RUN SIGERR", e)

try:
    with openminion.Agent(config_path=cfg, tools=[bad_return], session_id="disc") as agent:
        r = agent.run("call the tool", timeout_seconds=90)
    p("RESULT TYPE", type(r))
    p("RESULT FIELDS", sorted(n for n in dir(r) if not n.startswith("_")))
    for attr in ("run_state", "text", "run_id", "session_id", "id", "output", "error", "metadata", "stats"):
        try:
            p("  ATTR", attr, repr(getattr(r, attr))[:400])
        except Exception as e:
            p("  ATTRERR", attr, repr(e))
    try:
        p("RAW", json.dumps(r.raw, default=str)[:2500])
    except Exception as e:
        p("RAWERR", repr(e))
    try:
        p("MODEL DUMP", json.dumps(r.model_dump(), default=str)[:2500])
    except Exception as e:
        p("MDERR", repr(e))
    p("REQUESTS", len(sp.requests))
    p("USER TEXTS", sp.user_texts())
except Exception:
    p("RUN EXC", traceback.format_exc())

print("DONE")
