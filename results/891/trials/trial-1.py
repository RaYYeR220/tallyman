#!/usr/bin/env python3
"""DISCOVERY probe for issue #891 (compact session timeline)."""
import importlib.metadata as md
import importlib.util
import inspect
import json
import subprocess
import sys
from pathlib import Path


def emit(cid, claim, ok, observed, bug_specific=False, scope="here"):
    print("CHECK " + json.dumps({
        "id": cid, "claim": claim, "pass": bool(ok),
        "observed": str(observed)[:300], "bug_specific": bool(bug_specific),
        "scope": scope,
    }, ensure_ascii=False), flush=True)


def cli(*args, timeout=120):
    p = subprocess.run([sys.executable, "-m", "openminion", *args],
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def fmt(rc, o, e):
    return f"rc={rc}|OUT={o.strip()}|ERR={e.strip()}"


def dump_text(prefix, text, max_chunks=45):
    size = 280
    total = max(1, (len(text) + size - 1) // size)
    n = 0
    for i in range(0, len(text), size):
        if n >= max_chunks:
            break
        n += 1
        emit(f"{prefix}{n}", f"discovery source chunk {n}/{total}", True, text[i:i + size])


spec = importlib.util.find_spec("openminion")
PKG = Path(spec.origin).parent

# --- CLI surfaces -------------------------------------------------------
for cid, args in [("h1", ("--help",)), ("h2", ("sessions", "--help",)),
                  ("h3", ("sessions", "timeline", "--help")),
                  ("h4", ("debug", "timeline", "--help"))]:
    try:
        rc, o, e = cli(*args)
        emit(cid, f"CLI `openminion {' '.join(args)}` output", True, fmt(rc, o, e))
    except Exception as exc:
        emit(cid, f"CLI `openminion {' '.join(args)}` output", False, f"EXC {exc!r}")

for cid, args in [("u1", ("sessions", "timeline", "nosuch-abc123")),
                  ("u2", ("session", "timeline", "nosuch-abc123")),
                  ("u3", ("sessions", "timeline",)),
                  ("u4", ("sessions", "list", "--json"))]:
    try:
        rc, o, e = cli(*args)
        emit(cid, f"CLI `openminion {' '.join(args)}` output", True, fmt(rc, o, e))
    except Exception as exc:
        emit(cid, f"CLI `openminion {' '.join(args)}` output", False, f"EXC {exc!r}")

# --- version ------------------------------------------------------------
try:
    emit("v1", "installed openminion distribution version", True,
         f"version={md.version('openminion')} pkg={PKG.name}")
except Exception as exc:
    emit("v1", "installed openminion distribution version", False, f"EXC {exc!r}")

# --- slash command scan -------------------------------------------------
hits = []
for p in sorted(PKG.rglob("*.py")):
    try:
        t = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        continue
    if "/timeline" in t:
        lines = t.splitlines()
        idxs = [i for i, l in enumerate(lines) if "/timeline" in l]
        hits.append((str(p.relative_to(PKG)), idxs, lines))
emit("s1", "files implementing the /timeline slash command", bool(hits),
     "; ".join(f"{rel}:{[i + 1 for i in idxs][:8]}" for rel, idxs, _ in hits))
for rel, idxs, lines in hits[:2]:
    lo = max(0, idxs[0] - 30)
    hi = min(len(lines), idxs[0] + 70)
    dump_text("slash-", "\n".join(f"{i + 1}: {lines[i]}" for i in range(lo, hi)), max_chunks=18)

# --- session store API --------------------------------------------------
try:
    from openminion.modules.storage.runtime import session_store as ss
    names = [n for n in dir(ss) if not n.startswith("_")]
    emit("st1", "session_store public names", True, ",".join(names))
    for cname in [n for n in names if n[:1].isupper()]:
        cls = getattr(ss, cname)
        if not inspect.isclass(cls):
            continue
        meths = [m for m in dir(cls) if not m.startswith("_")]
        emit(f"st-{cname[:16]}", f"methods of session_store.{cname}", True, ",".join(meths))
except Exception as exc:
    emit("st1", "session_store public names", False, f"EXC {exc!r}")

# --- timeline presentation API ------------------------------------------
try:
    from openminion.cli.presentation import session_timeline as st
    emit("tl1", "session_timeline public names", True,
         ",".join(n for n in dir(st) if not n.startswith("_")))
    for fn in ("build_timeline", "render_timeline", "timeline_payload"):
        f = getattr(st, fn, None)
        if f is not None:
            emit(f"tl-{fn}", f"signature of {fn}", True, f"{fn}{inspect.signature(f)}")
    dump_text("tl-src-", Path(st.__file__).read_text(encoding="utf-8", errors="replace"), max_chunks=40)
except Exception as exc:
    emit("tl1", "session_timeline public names", False, f"EXC {exc!r}")

# --- sessions command source --------------------------------------------
try:
    p = PKG / "cli" / "commands" / "sessions.py"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    sel = [f"{i + 1}: {l}" for i, l in enumerate(lines)
           if 340 <= i + 1 <= 410 or 515 <= i + 1 <= 575]
    dump_text("cmd-", "\n".join(sel), max_chunks=20)
except Exception as exc:
    emit("cmd1", "sessions.py timeline source region", False, f"EXC {exc!r}")

print("DONE", flush=True)
