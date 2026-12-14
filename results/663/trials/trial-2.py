import ast, dataclasses, importlib, importlib.metadata as md, inspect, json, platform


def clip(t, n=270):
    return " ".join(str(t).split())[:n]


def add(cid, obs):
    print("CHECK " + json.dumps({"id": cid, "claim": "explore", "pass": True,
                                 "observed": clip(obs), "bug_specific": False, "scope": "here"}), flush=True)


rt = importlib.import_module("openminion.tools.blockchain.runtime")
src = inspect.getsource(rt)
tree = ast.parse(src)
add("v", f"openminion={md.version('openminion')} py={platform.python_version()} plat={platform.system()}")

fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}


def calls_of(node):
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Attribute):
                parts = []
                cur = f
                while isinstance(cur, ast.Attribute):
                    parts.append(cur.attr)
                    cur = cur.value
                if isinstance(cur, ast.Name):
                    parts.append(cur.id)
                out.append(".".join(reversed(parts)))
            elif isinstance(f, ast.Name):
                out.append(f.id)
    return sorted(set(out))


def body_text(node, module_src):
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    segs = []
    for st in body:
        seg = ast.get_source_segment(module_src, st)
        if seg is None:
            continue
        segs.append(" ".join(seg.split()))
    return "\n".join(segs)


def emit_source(prefix, name):
    node = fns.get(name) or classes.get(name)
    if node is None:
        add(prefix + "00", f"{name}: NOT FOUND in runtime module")
        return
    text = body_text(node, src)
    chunks = [text[j:j + 265] for j in range(0, len(text), 265)]
    if not chunks:
        add(prefix + "00", f"{name}: empty body")
        return
    for i, chunk in enumerate(chunks, start=1):
        add(f"{prefix}{i:02d}", chunk)


callers = []
for n in ast.walk(tree):
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_pending_nonce":
        enc = None
        for f in fns.values():
            if f.lineno <= n.lineno <= (f.end_lineno or f.lineno):
                enc = f.name
        callers.append((enc, n.lineno))
add("callers", f"_pending_nonce callers: {callers}")
send_fn = None
for enc, ln in callers:
    if enc not in ("_build_prepared_transaction",):
        send_fn = enc
add("sendfn", f"other caller (send path): {send_fn}")

for name in ("_pending_nonce", "_build_prepared_transaction", "prepare_transaction", "_rpc"):
    node = fns.get(name)
    if node is not None:
        add(f"calls_{name}", f"calls: {calls_of(node)}")
    emit_source("s_" + name + "_", name)

if send_fn:
    node = fns.get(send_fn)
    if node is not None:
        add(f"calls_{send_fn}", f"calls: {calls_of(node)}")
    emit_source("s_send_", send_fn)

for cname in ("BlockchainToolRuntimeConfig", "BlockchainToolRuntimeConfigProtocol"):
    obj = getattr(rt, cname, None)
    if obj is None:
        continue
    try:
        fields = [(f.name, getattr(f, "default", None)) for f in dataclasses.fields(obj)]
        add(f"cfg_{cname}", f"fields: {fields}")
    except Exception as exc:
        add(f"cfg_{cname}", f"not a dataclass: {type(exc).__name__}")

rbc = getattr(rt, "resolve_blockchain_config", None)
if rbc is not None:
    try:
        add("rbc_module", f"module={rbc.__module__} sig={inspect.signature(rbc)}")
        osrc = inspect.getsource(sys_mod := importlib.import_module(rbc.__module__))
        ofuncs = {n.name: n for n in ast.parse(osrc).body if isinstance(n, ast.FunctionDef)}
        oclasses = {n.name: n for n in ast.parse(osrc).body if isinstance(n, ast.ClassDef)}
        node = ofuncs.get(rbc.__name__)
        if node is not None:
            text = body_text(node, osrc)
            for i, chunk in enumerate([text[j:j + 265] for j in range(0, len(text), 265)], start=1):
                add(f"s_rbc_{i:02d}", chunk)
        for cname, cnode in oclasses.items():
            if "Config" in cname:
                text = body_text(cnode, osrc)
                add(f"cls_{cname}", text[:265])
    except Exception as exc:
        add("rbc_err", f"{type(exc).__name__}: {exc}")
print("DONE")
