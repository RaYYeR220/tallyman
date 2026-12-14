#!/usr/bin/env python3
"""Trial 4: dump exact source of the classification core and telemetry path for both releases."""
import json, os, re, inspect, ast
import openminion

ROOT = os.path.dirname(os.path.abspath(inspect.getfile(openminion)))

def read(rel):
    p = os.path.join(ROOT, rel)
    return open(p, encoding="utf-8", errors="replace").read().splitlines()

def chunk(cid, text, claim):
    text = text or ""
    parts = [text[i:i+290] for i in range(0, len(text), 290)] or [""]
    for k, part in enumerate(parts):
        suffix = "" if k == 0 else chr(97 + k)
        print("CHECK " + json.dumps({"id": "%s%s" % (cid, suffix), "claim": claim,
                                     "pass": True, "observed": part,
                                     "bug_specific": False, "scope": "here"},
                                    ensure_ascii=False), flush=True)

def region(rel, lo, hi):
    lines = read(rel)
    return "\n".join("%d:%s" % (i + 1, lines[i].rstrip()) for i in range(lo - 1, min(hi, len(lines))))

def find_file(needle, ext=".py"):
    for dp, dn, fn in os.walk(ROOT):
        for f in fn:
            if f.endswith(ext):
                p = os.path.join(dp, f)
                try:
                    if needle in open(p, encoding="utf-8", errors="replace").read():
                        yield os.path.relpath(p, ROOT).replace("\\", "/")
                except Exception:
                    pass

def top_defs(rel):
    tree = ast.parse("\n".join(read(rel)))
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append("%s@%d" % (node.name, node.lineno))
    return ", ".join(out)

# A: classification core
chunk("a1", region("modules/tool/executor.py", 263, 300), "Source of modules/tool/executor.py lines 263-300 (execution fact stamping / denial classification).")
# B: rest of the stamping function
chunk("b1", region("modules/tool/executor.py", 300, 345), "Source of modules/tool/executor.py lines 300-345 (continuation of execution fact stamping).")
# C: telemetry emission path
chunk("c1", region("modules/brain/tools/executor/tool.py", 866, 915), "Source of modules/brain/tools/executor/tool.py lines 866-915 (tool.completed terminal telemetry).")
# D: result class
classes = list(find_file("class ToolResult"))
chunk("d1", "ToolResult files: " + ", ".join(classes[:5]), "Files defining the tool result class.")
for cf in classes[:2]:
    txt = "\n".join(read(cf))
    m = re.search(r"class ToolResult\b.*?(?=\nclass |\Z)", txt, re.S)
    if m:
        chunk("d2", m.group(0)[:1500], "Definition of the tool result class carrying state/status/error facts (%s)." % cf)
        break
# E: function inventory of modules/tool/executor.py
chunk("e1", top_defs("modules/tool/executor.py"), "Top-level function inventory of modules/tool/executor.py.")

print("DONE")
