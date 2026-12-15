import json, importlib, inspect, ast, textwrap

def emit(cid, claim, ok, observed):
    print("CHECK " + json.dumps({"id": str(cid), "claim": str(claim), "pass": bool(ok),
          "observed": str(observed)[:130], "bug_specific": False, "scope": "here"},
          ensure_ascii=False), flush=True)

def comp(s, n=130):
    return " ".join(str(s).split())[:n]

import openminion

try:
    cm = importlib.import_module("openminion.modules.tool.runtime.context")
    tree = ast.parse(textwrap.dedent(inspect.getsource(cm.RuntimeContext)))
    attrs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                    attrs.append(t.attr)
    emit("ctx", "RuntimeContext instance attributes", True, "attrs=" + ",".join(attrs))
except Exception as e:
    emit("ctx", "RuntimeContext attributes", False, repr(e))

try:
    pl = importlib.import_module("openminion.tools.file.plugin")
    emit("plugb", "file plugin backend lookup source", True, comp(inspect.getsource(pl._get_backend)))
except Exception as e:
    emit("plugb", "backend lookup", False, repr(e))

try:
    cat = importlib.import_module("openminion.modules.tool.registry.catalog")
    emit("spec", "ToolSpec fields and registry_toolspec funcs", True,
         comp("ToolSpec=" + ",".join(getattr(cat.ToolSpec, "model_fields", {}).keys()) +
              " | rts=" + ",".join(n for n, v in vars(importlib.import_module("openminion.modules.tool.runtime.registry_toolspec")).items() if inspect.isfunction(v))))
except Exception as e:
    emit("spec", "ToolSpec fields", False, repr(e))

try:
    reg = importlib.import_module("openminion.modules.tool.registry")
    meths = [n for n, v in vars(reg.ToolRegistry).items() if callable(v)]
    top = [n for n, v in vars(reg).items() if callable(v) and not n.startswith("_") and getattr(v, "__module__", "") == reg.__name__]
    emit("reg", "ToolRegistry methods and module level functions", True,
         comp("m=" + ",".join(meths) + " f=" + ",".join(top)))
except Exception as e:
    emit("reg", "ToolRegistry methods", False, repr(e))

print("DONE")
