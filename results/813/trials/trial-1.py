import json, os, subprocess, sys, inspect, importlib, pkgutil

def emit(cid, claim, ok, observed, bug=False, scope="here"):
    rec = {"id": str(cid), "claim": str(claim), "pass": bool(ok),
           "observed": str(observed)[:300], "bug_specific": bool(bug), "scope": scope}
    print("CHECK " + json.dumps(rec, ensure_ascii=False), flush=True)

def windows(cid0, text, keyword, count=3, width=260):
    text = text or ""
    idx = 0; k = 0
    while k < count:
        i = text.find(keyword, idx)
        if i < 0:
            break
        emit(f"{cid0}.{k}", "window " + keyword, True, text[max(0, i-120):i+width])
        idx = i + len(keyword); k += 1
    if k == 0:
        emit(f"{cid0}.none", "window " + keyword, True, "NOTFOUND " + keyword)

try:
    import openminion
    emit("v", "installed openminion version", True, getattr(openminion, "__version__", "no __version__"))
    emit("top", "top-level public names", True, json.dumps([n for n in dir(openminion) if not n.startswith("_")]))
except Exception as e:
    emit("v", "import openminion", False, repr(e))

try:
    reg = importlib.import_module("openminion.modules.tool.registry")
    emit("regmod", "registry module names", True, json.dumps([n for n in dir(reg) if not n.startswith("_")]))
    if hasattr(reg, "ToolRegistry"):
        src = inspect.getsource(reg.ToolRegistry)
        windows("regdef", src, "def ", 10)
        windows("regspec", src, "ToolSpec", 4)
except Exception as e:
    emit("regmod", "registry module", False, repr(e))

try:
    cat = importlib.import_module("openminion.modules.tool.registry.catalog")
    emit("spec", "ToolSpec fields", True, json.dumps(list(getattr(cat.ToolSpec, "model_fields", {}).keys())))
    emit("specsrc", "ToolSpec source head", True, inspect.getsource(cat.ToolSpec)[:280])
except Exception as e:
    emit("spec", "ToolSpec", False, repr(e))

try:
    cm = importlib.import_module("openminion.modules.tool.runtime.context")
    emit("ctxsig", "RuntimeContext signature", True, str(inspect.signature(cm.RuntimeContext)))
    emit("ctxf", "RuntimeContext fields/attrs", True, json.dumps(list(getattr(cm.RuntimeContext, "model_fields", {}).keys()) or [n for n in dir(cm.RuntimeContext) if not n.startswith("_")]))
    src = inspect.getsource(cm)
    windows("ctxbackend", src, "backend", 4)
    windows("ctxws", src, "workspace", 4)
except Exception as e:
    emit("ctxsig", "RuntimeContext", False, repr(e))

try:
    cli = importlib.import_module("openminion.modules.tool.cli.runtime")
    src = inspect.getsource(cli)
    i = src.find("RuntimeContext(")
    emit("clictx", "cli runtime ctx idx", True, str(i))
    windows("clictx", src[max(0, i-1600):i+1600] if i >= 0 else src, "def ", 6)
except Exception as e:
    emit("clictx", "cli runtime", False, repr(e))

try:
    rts = importlib.import_module("openminion.modules.tool.runtime.registry_toolspec")
    src = inspect.getsource(rts)
    emit("rtsnames", "registry_toolspec names", True, json.dumps([n for n in dir(rts) if not n.startswith("_")]))
    windows("rtsdef", src, "def ", 6)
    windows("rtsctx", src, "RuntimeContext(", 2)
except Exception as e:
    emit("rtsnames", "registry_toolspec", False, repr(e))

try:
    fr = importlib.import_module("openminion.tools.file.registrar")
    emit("frmt", "FILE_MODEL_TOOLS ids", True, json.dumps([getattr(d, "model_tool_id", None) for d in fr.FILE_MODEL_TOOLS]))
    emit("frrb", "FILE_RUNTIME_BINDINGS ids", True, json.dumps([getattr(d, "runtime_tool_id", None) for d in fr.FILE_RUNTIME_BINDINGS]))
    emit("frdef", "ModelToolDef fields", True, json.dumps(list(getattr(fr.ModelToolDef, "model_fields", {}).keys())))
    emit("frreg", "REGISTRAR attrs", True, json.dumps([n for n in dir(fr.REGISTRAR) if not n.startswith("_")]))
    windows("frsrc", inspect.getsource(type(fr.REGISTRAR)), "def ", 8)
except Exception as e:
    emit("frmt", "file registrar", False, repr(e))

try:
    pl = importlib.import_module("openminion.tools.file.plugin")
    emit("plnames", "file plugin public names", True, json.dumps([n for n in dir(pl) if not n.startswith("__")]))
    src = inspect.getsource(pl)
    windows("plb", src, "def _get_backend", 2)
    windows("plr", src, "def resolve_path", 2)
except Exception as e:
    emit("plnames", "file plugin", False, repr(e))

try:
    import openminion.tools.file as FT
    emit("ftsubs", "file package submodules", True, json.dumps([m.name for m in pkgutil.iter_modules(FT.__path__)]))
except Exception as e:
    emit("ftsubs", "file submodules", False, repr(e))

try:
    import openminion
    backends = []
    ro = []
    for mi in pkgutil.walk_packages(openminion.__path__, "openminion."):
        try:
            mod = importlib.import_module(mi.name)
        except Exception:
            continue
        if hasattr(mod, "is_tool_blocked_by_readonly"):
            f = getattr(mod, "is_tool_blocked_by_readonly")
            try:
                sg = str(inspect.signature(f))
            except Exception:
                sg = "?"
            ro.append(mi.name + "::" + sg)
        for n in dir(mod):
            o = getattr(mod, n, None)
            if inspect.isclass(o) and hasattr(o, "mkdir") and hasattr(o, "copy_file"):
                backends.append(mi.name + "." + n)
    emit("backends", "classes with mkdir+copy_file", True, json.dumps(backends))
    emit("ro", "is_tool_blocked_by_readonly locations", True, json.dumps(ro))
except Exception as e:
    emit("backends", "package scan", False, repr(e))

try:
    api = importlib.import_module("openminion.api")
    emit("api", "openminion.api names", True, json.dumps([n for n in dir(api) if not n.startswith("_")]))
except Exception as e:
    emit("api", "api module", False, repr(e))

for a in (["--help"], ["tool", "--help"], ["tools", "--help"]):
    try:
        r = subprocess.run([sys.executable, "-m", "openminion"] + a, capture_output=True, text=True, timeout=120)
        emit("cli_" + "_".join(x.strip("-") for x in a), "CLI " + " ".join(a), True, (r.stdout or "")[:250])
    except Exception as e:
        emit("cli_" + "_".join(x.strip("-") for x in a), "CLI " + " ".join(a), False, repr(e))

print("DONE")
