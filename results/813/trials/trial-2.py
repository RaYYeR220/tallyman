import json, importlib, inspect, pkgutil

def emit(cid, claim, ok, observed, bug=False, scope="here"):
    print("CHECK " + json.dumps({"id": str(cid), "claim": str(claim), "pass": bool(ok),
          "observed": str(observed)[:300], "bug_specific": bool(bug), "scope": scope},
          ensure_ascii=False), flush=True)

import openminion

try:
    cm = importlib.import_module("openminion.modules.tool.runtime.context")
    R = cm.RuntimeContext
    try: sig = str(inspect.signature(R.__init__))
    except Exception as e: sig = "ERR" + repr(e)[:60]
    fields = list(getattr(R, "__dataclass_fields__", {}).keys()) or list(getattr(R, "model_fields", {}).keys())
    emit("ctx", "RuntimeContext init signature and fields", True, sig + " F=" + ",".join(map(str, fields))[:120])
except Exception as e:
    emit("ctx", "RuntimeContext", False, repr(e))

try:
    cands = []
    for mi in pkgutil.walk_packages(openminion.__path__, "openminion."):
        try: mod = importlib.import_module(mi.name)
        except Exception: continue
        for n in dir(mod):
            o = getattr(mod, n, None)
            if inspect.isclass(o) and hasattr(o, "mkdir") and hasattr(o, "copy_file"):
                def sg(x):
                    try: return str(inspect.signature(x))
                    except Exception: return "?"
                cands.append("%s.%s%s mkdir%s copy%s" % (mi.name, n, sg(o.__init__), sg(o.mkdir), sg(o.copy_file)))
    emit("backends", "backend classes exposing mkdir and copy_file", True, ("; ".join(cands))[:280])
except Exception as e:
    emit("backends", "backend scan", False, repr(e))

try:
    ro = []
    for mi in pkgutil.walk_packages(openminion.__path__, "openminion."):
        try: mod = importlib.import_module(mi.name)
        except Exception: continue
        for n in dir(mod):
            if "readonly" in n.lower():
                o = getattr(mod, n, None)
                if callable(o):
                    try: ro.append("%s.%s%s" % (mi.name, n, inspect.signature(o)))
                    except Exception: ro.append("%s.%s" % (mi.name, n))
    emit("ro", "read-only blocking helpers", True, ("; ".join(ro))[:190])
except Exception as e:
    emit("ro", "readonly scan", False, repr(e))

print("DONE")
