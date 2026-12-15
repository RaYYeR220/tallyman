import importlib, inspect, json, pkgutil, sys, traceback

def emit(cid, claim, ok, observed, bug=False, scope="here"):
    payload = {"id": str(cid), "claim": str(claim), "pass": bool(ok),
               "observed": str(observed)[:300], "bug_specific": bool(bug), "scope": scope}
    try:
        print("CHECK " + json.dumps(payload, ensure_ascii=False))
    except Exception:
        print("CHECK " + json.dumps({"id": str(cid), "claim": str(claim), "pass": False,
                                     "observed": "emit failed", "bug_specific": False, "scope": scope}))

def dump(prefix, claim, text, limit=14, size=300):
    text = str(text)
    total = min(len(text), limit * size)
    if total == 0:
        emit(prefix + "_empty", claim, True, "<empty>")
    for i in range(0, total, size):
        emit(f"{prefix}_{i//size}", claim, True, text[i:i+size])

def imp(dotted):
    try:
        return importlib.import_module(dotted)
    except Exception:
        return None

try:
    try:
        import openminion
        emit("d1", "installed openminion version and location", True,
             f"ver={getattr(openminion,'__version__','?')} file={getattr(openminion,'__file__','?')} path={list(getattr(openminion,'__path__',[]))}")
    except Exception as exc:
        emit("d1", "installed openminion version and location", False, repr(exc))

    pol = None
    for c in ("openminion.modules.task.project.policy", "modules.task.project.policy"):
        pol = imp(c)
        if pol is not None:
            emit("d2", "policy module import path", True, c)
            break
    if pol is None:
        emit("d2", "policy module import path", False, "cannot import policy module")
    else:
        dump("d3", "source of security_repair_child_scope", inspect.getsource(pol.security_repair_child_scope))
        dump("d4", "source of security_repair_child_matches", inspect.getsource(pol.security_repair_child_matches))

    lp = None
    for c in ("openminion.modules.task.runtime.lifecycle_progress", "modules.task.runtime.lifecycle_progress"):
        lp = imp(c)
        if lp is not None:
            emit("d5", "lifecycle_progress module import path", True, c)
            break
    if lp is None:
        emit("d5", "lifecycle_progress module import path", False, "cannot import lifecycle_progress")
    else:
        for nm in ("mutate_task_metadata", "update_task_metadata"):
            fn = getattr(lp, nm, None)
            if fn is None:
                emit(f"d6_{nm}", f"source of {nm}", False, "attribute missing")
            else:
                dump(f"d6_{nm}", f"source of {nm}", inspect.getsource(fn))
        mgr = None
        for nm, obj in vars(lp).items():
            if inspect.isclass(obj) and hasattr(obj, "mutate_task_metadata"):
                mgr = obj
                emit("d7", "manager class name and signature", True,
                     f"{nm} sig={inspect.signature(obj)} file={getattr(obj,'__module__','?')}")
                break
        if mgr is None:
            emit("d7", "manager class name and signature", False, "no class with mutate_task_metadata")
        else:
            emit("d8", "manager public method list", True,
                 ",".join(sorted(n for n in dir(mgr) if not n.startswith('_')))[:300])
            dump("d9", "manager __init__ source", inspect.getsource(mgr.__init__), limit=8)
            try:
                dump("d10", "manager get_task source", inspect.getsource(mgr.get_task), limit=6)
            except Exception:
                pass
            try:
                repo_cls = getattr(mgr, "_lifecycle_repository", None)
                emit("d11", "repository attribute on manager class", True, str(repo_cls)[:300])
                for attr in dir(mgr):
                    if "repo" in attr.lower():
                        emit("d11b", "repository-ish attribute names", True, attr)
            except Exception as exc:
                emit("d11", "repository attribute on manager class", False, repr(exc))

    tms = []
    for base in ("openminion.modules.task", "modules.task"):
        pkg = imp(base)
        if pkg is None or not hasattr(pkg, "__path__"):
            continue
        for m in pkgutil.walk_packages(pkg.__path__, prefix=base + "."):
            try:
                mod = importlib.import_module(m.name)
            except Exception:
                continue
            for nm, obj in vars(mod).items():
                if inspect.isclass(obj) and "TaskManager" in nm:
                    try:
                        sig = str(inspect.signature(obj))
                    except Exception:
                        sig = "?"
                    tms.append(f"{m.name}.{nm}{sig}")
        if tms:
            break
    emit("d12", "TaskManager classes discovered", True, "; ".join(tms)[:300] or "none found")
except Exception:
    emit("dz", "discovery crashed", False, traceback.format_exc()[-280:])

print("DONE")
