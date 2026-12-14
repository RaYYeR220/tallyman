from __future__ import annotations

import hashlib
import importlib
import importlib.metadata as md
import inspect
import json
import pkgutil
import shutil
import tempfile
from pathlib import Path

PAYLOAD = b"issue-484 acceptance probe payload\n"
CAS_PAYLOAD = b"issue-484 cas consumer payload\n"
FIRST_EXT, SECOND_EXT = "txt", "json"
FIRST_MEDIA, SECOND_MEDIA = "text/plain", "application/json"
UNREL_A, UNREL_B = ".aaa-unrelated", ".zzz-unrelated"
UNREL_DATA = b"unrelated-payload"
BASE = Path(tempfile.mkdtemp(prefix="i484-"))


def emit(cid, claim, passed, observed, bug_specific=False, scope="here"):
    print("CHECK " + json.dumps({
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }), flush=True)


def safe(cid, claim, fn, bug_specific=False, scope="here"):
    try:
        ok, obs = fn()
    except Exception as e:
        ok, obs = False, "EXC %s: %s" % (type(e).__name__, e)
    emit(cid, claim, ok, obs, bug_specific, scope)


def pick(obj, *keys):
    if obj is None:
        return None
    for k in keys:
        if isinstance(obj, dict):
            if k in obj and obj[k] is not None:
                return obj[k]
            continue
        v = getattr(obj, k, None)
        if v is not None:
            return v
    return None


def ref_path(ref):
    for k in ("path", "file_path", "filename", "target", "name"):
        v = pick(ref, k)
        if v:
            return str(v)
    return None


def ref_hash(ref):
    v = pick(ref, "hash", "sha256", "digest")
    return str(v) if v else None


def _named(fn):
    try:
        params = inspect.signature(fn).parameters
    except Exception:
        return set(), False
    names = {p.name for p in params.values()
             if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    varkw = any(p.kind == p.VAR_KEYWORD for p in params.values())
    return names, varkw


def _coerce(obj):
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj)
    if isinstance(obj, str):
        return obj.encode()
    if hasattr(obj, "read"):
        try:
            d = obj.read()
        except Exception:
            return None
        try:
            obj.close()
        except Exception:
            pass
        if isinstance(d, str):
            d = d.encode()
        return bytes(d) if isinstance(d, (bytes, bytearray)) else None
    return None


READ_NAMES = ("open", "read", "get", "get_bytes", "read_bytes", "fetch", "load")


def read_digest(store, digest):
    for name in READ_NAMES:
        fn = getattr(store, name, None)
        if not callable(fn):
            continue
        try:
            obj = fn(digest)
        except TypeError:
            try:
                obj = fn(digest, "rb")
            except FileNotFoundError:
                return "FileNotFoundError", b"", name
            except Exception as e:
                return "exc:%s" % type(e).__name__, b"", name
        except FileNotFoundError:
            return "FileNotFoundError", b"", name
        except Exception as e:
            return "exc:%s" % type(e).__name__, b"", name
        data = _coerce(obj)
        if data is None:
            return "unreadable:%s" % type(obj).__name__, b"", name
        return "ok", data, name
    return "missing", b"", None


def exists_digest(store, digest):
    fn = getattr(store, "exists", None)
    if not callable(fn):
        return "missing", None
    try:
        return "ok", bool(fn(digest))
    except Exception as e:
        return "exc:%s" % type(e).__name__, None


def delete_digest(store, digest):
    fn = getattr(store, "delete", None)
    if not callable(fn):
        return "missing"
    try:
        return "ok:" + repr(fn(digest))[:40]
    except Exception as e:
        return "exc:%s" % type(e).__name__


def stat_digest(store, digest):
    fn = getattr(store, "stat", None)
    if not callable(fn):
        return None
    try:
        return fn(digest)
    except Exception:
        return None


def discover():
    classes = {}
    mods = []
    try:
        import openminion.modules.storage as sp
        mods.append(sp)
        for m in pkgutil.walk_packages(sp.__path__, sp.__name__ + "."):
            try:
                mods.append(importlib.import_module(m.name))
            except Exception:
                pass
    except Exception:
        pass
    for mod in mods:
        for name, obj in vars(mod).items():
            if inspect.isclass(obj) and getattr(obj, "__module__", "") == getattr(mod, "__name__", ""):
                classes.setdefault(name, obj)
    blob_cls = None
    for pref in ("BlobStoreFS", "FileSystemBlobStore", "BlobStore"):
        if pref in classes:
            blob_cls = classes[pref]
            break
    if blob_cls is None:
        for n, c in classes.items():
            if "Blob" in n and "Store" in n and "CAS" not in n:
                blob_cls = c
                break
    cas_cls = None
    for pref in ("FileSystemCASBlobStore",):
        if pref in classes:
            cas_cls = classes[pref]
            break
    if cas_cls is None:
        for n, c in classes.items():
            if "CAS" in n and c is not blob_cls:
                cas_cls = c
                break
    ref_cls = None
    for n, c in classes.items():
        if "BlobRef" in n:
            ref_cls = c
            break
    return blob_cls, cas_cls, ref_cls, classes


BLOB_CLS, CAS_CLS, REF_CLS, ALL_CLASSES = discover()

ROOT_KW = ("root", "base_dir", "root_dir", "base_path", "path", "directory", "dir",
           "store_root", "data_root", "blob_root", "storage_root", "artifacts_root",
           "target_root", "location", "store_path")


def instantiate(cls, root):
    sig = inspect.signature(cls)
    params = [p for p in sig.parameters.values() if p.name != "self"]
    pnames = [p.name for p in params]
    root_kw = next((c for c in ROOT_KW if c in pnames), None)
    attempts = []
    if root_kw:
        req = [p for p in params if p.default is p.empty
               and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
               and p.name != root_kw]
        if not req:
            attempts.append(lambda: cls(**{root_kw: str(root)}))
    attempts.append(lambda: cls(str(root)))
    attempts.append(lambda: cls(root))
    attempts.append(lambda: cls())
    last = None
    for a in attempts:
        try:
            return a()
        except Exception as e:
            last = e
    raise last or RuntimeError("cannot instantiate %s" % cls)


def put_bytes(store, data, ext=None, media_type=None):
    fn = store.put_bytes
    names, varkw = _named(fn)
    kw = {}
    if ext is not None:
        if "ext" in names:
            kw["ext"] = ext
        elif "extension" in names:
            kw["extension"] = ext
        elif varkw:
            kw["ext"] = ext
    if media_type is not None:
        for k in ("media_type", "mime_type", "content_type"):
            if k in names:
                kw[k] = media_type
                break
        else:
            if varkw:
                kw["media_type"] = media_type
    return fn(data, **kw)


def locate(root, digest, ref):
    p = ref_path(ref)
    if p:
        pp = Path(p)
        if pp.exists():
            return pp.parent, pp
    for f in sorted(Path(root).rglob(digest + "*")):
        if f.is_file():
            return f.parent, f
    return None, None


def new_root(tag):
    r = BASE / tag
    r.mkdir(parents=True, exist_ok=True)
    return r


def sidecars(root, digest):
    out = []
    for p in sorted(Path(root).rglob("*.json")):
        if not p.name.startswith(digest):
            continue
        try:
            raw = p.read_text()
        except Exception:
            continue
        out.append((p.name[:28], raw[:110]))
    return out


# ---------------------------------------------------------------- checks

def check_c1():
    try:
        ver = md.version("openminion")
    except Exception:
        ver = "?"
    mod = None
    try:
        m = importlib.import_module("openminion.modules.storage.backends.blob_store")
        mod = getattr(m, "__file__", "?")
    except Exception as e:
        mod = "ERR:%s" % type(e).__name__
    ok = ver != "?" and BLOB_CLS is not None
    return ok, "dist=openminion==%s attr=%s blob_cls=%s blob_mod=%s" % (
        ver, getattr(importlib.import_module("openminion"), "__version__", "?"),
        getattr(BLOB_CLS, "__name__", None), mod)


def check_c2():
    if BLOB_CLS is None:
        return False, "BlobStoreFS class not found in openminion.modules.storage"
    bs = sorted(a for a in dir(BLOB_CLS) if not a.startswith("_"))
    cas = sorted(a for a in dir(CAS_CLS) if not a.startswith("_")) if CAS_CLS else []
    try:
        psig = str(inspect.signature(BLOB_CLS.put_bytes))
    except Exception:
        psig = "(?)"
    need_bs = {"put_bytes", "exists", "delete"}
    need_cas = {"exists", "delete"}
    ok = need_bs.issubset(set(bs)) and bool(cas) and need_cas.issubset(set(cas))
    return ok, "BS=%s put_bytes%s CAS=%s cas_attrs=%s" % (
        ",".join(bs[:14]), psig, getattr(CAS_CLS, "__name__", None), ",".join(cas[:12]))


def check_c3():
    root = new_root("c3")
    store = instantiate(BLOB_CLS, root)
    ref = put_bytes(store, PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    digest = ref_hash(ref) or hashlib.sha256(PAYLOAD).hexdigest()
    e1, v1 = exists_digest(store, digest)
    s1, d1, m1 = read_digest(store, digest)
    dl = delete_digest(store, digest)
    e2, v2 = exists_digest(store, digest)
    s2, d2, _ = read_digest(store, digest)
    ok = (e1 == "ok" and v1 is True and s1 == "ok" and d1 == PAYLOAD
          and e2 == "ok" and v2 is False and s2 in ("FileNotFoundError", "missing"))
    return ok, "digest=%s before exists=%s read=%s/%dB(%s) delete=%s after exists=%s read=%s" % (
        digest[:12], v1, s1, len(d1), m1, dl, v2, s2)


def _cas_on(root):
    cas = instantiate(CAS_CLS, root)
    croot = None
    for a in ("root", "base_dir", "root_dir", "path", "_root", "store_root", "data_root", "_base"):
        v = getattr(cas, a, None)
        if isinstance(v, (str, Path)) and Path(v).exists():
            croot = Path(v)
            break
    if croot is not None and croot.resolve() != Path(root).resolve():
        shutil.copytree(str(root), str(croot), dirs_exist_ok=True)
    return cas, croot


def check_c4():
    root = new_root("c4")
    store = instantiate(BLOB_CLS, root)
    ref = put_bytes(store, CAS_PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    digest = ref_hash(ref) or hashlib.sha256(CAS_PAYLOAD).hexdigest()
    cas, croot = _cas_on(root)
    e1, v1 = exists_digest(cas, digest)
    s1, d1, m1 = read_digest(cas, digest)
    dl = delete_digest(cas, digest)
    e2, v2 = exists_digest(cas, digest)
    s2, d2, _ = read_digest(cas, digest)
    ok = (e1 == "ok" and v1 is True and s1 == "ok" and d1 == CAS_PAYLOAD
          and e2 == "ok" and v2 is False and s2 in ("FileNotFoundError", "missing"))
    return ok, "cas=%s croot=%s before exists=%s read=%s/%dB(%s) delete=%s after exists=%s read=%s" % (
        getattr(CAS_CLS, "__name__", None), croot, v1, s1, len(d1), m1, dl, v2, s2)


def check_c5():
    root = new_root("c5")
    store = instantiate(BLOB_CLS, root)
    ref = put_bytes(store, PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    digest = ref_hash(ref) or hashlib.sha256(PAYLOAD).hexdigest()
    bdir, bfile = locate(root, digest, ref)
    if bdir is None:
        return False, "blob file not found for digest %s" % digest[:12]
    ua = bdir / (digest + UNREL_A)
    ub = bdir / (digest + UNREL_B)
    ua.write_bytes(UNREL_DATA)
    ub.write_bytes(UNREL_DATA)
    s, d, m = read_digest(store, digest)
    st = stat_digest(store, digest)
    spath = ref_path(st)
    resolved_ok = spath is None or Path(spath).name == bfile.name
    ok = (s == "ok" and d == PAYLOAD) and resolved_ok
    return ok, "owned=%s unrelated=%s read=%s data=%r resolved=%s stat_path=%s" % (
        bfile.name[:24], ua.name[-16:], s, d[:24], resolved_ok, (spath or "-")[-20:])


def check_c6():
    root = new_root("c6")
    store = instantiate(BLOB_CLS, root)
    ref = put_bytes(store, PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    digest = ref_hash(ref) or hashlib.sha256(PAYLOAD).hexdigest()
    bdir, bfile = locate(root, digest, ref)
    if bdir is None:
        return False, "blob file not found for digest %s" % digest[:12]
    ua = bdir / (digest + UNREL_A)
    ub = bdir / (digest + UNREL_B)
    ua.write_bytes(UNREL_DATA)
    ub.write_bytes(UNREL_DATA)
    dl = delete_digest(store, digest)
    a_intact = ua.exists() and ua.read_bytes() == UNREL_DATA
    b_intact = ub.exists() and ub.read_bytes() == UNREL_DATA
    owned_gone = not bfile.exists()
    ok = a_intact and b_intact and owned_gone
    return ok, "delete=%s owned_gone=%s unrelated_a_intact=%s unrelated_b_intact=%s" % (
        dl, owned_gone, a_intact, b_intact)


def check_c7():
    root = new_root("c7")
    store = instantiate(BLOB_CLS, root)
    r1 = put_bytes(store, PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    r2 = put_bytes(store, PAYLOAD, ext=SECOND_EXT, media_type=SECOND_MEDIA)
    digest = ref_hash(r1) or hashlib.sha256(PAYLOAD).hexdigest()
    same_hash = (ref_hash(r1) == ref_hash(r2))
    bdir, bfile = locate(root, digest, r1)
    names = sorted(p.name for p in Path(root).rglob(digest + "*") if p.is_file())
    txt = bdir / (digest + "." + FIRST_EXT) if bdir else None
    jsn = bdir / (digest + "." + SECOND_EXT) if bdir else None
    ok = bool(txt and txt.exists() and jsn and jsn.exists())
    return ok, "same_hash=%s owned_files=%s txt_exists=%s json_exists=%s" % (
        same_hash, [n[-12:] for n in names], bool(txt and txt.exists()), bool(jsn and jsn.exists()))


def check_c8():
    root = new_root("c8")
    store = instantiate(BLOB_CLS, root)
    put_bytes(store, PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    put_bytes(store, PAYLOAD, ext=SECOND_EXT, media_type=SECOND_MEDIA)
    digest = hashlib.sha256(PAYLOAD).hexdigest()
    st = stat_digest(store, digest)
    stat_media = pick(st, "media_type", "mediaType", "content_type", "mime_type")
    sc = sidecars(root, digest)
    persisted = "text/plain" in (stat_media or "") or any("text/plain" in raw for _, raw in sc)
    ok = bool(persisted)
    return ok, "stat_media=%s sidecars=%s first_write_media_persisted=%s" % (
        stat_media, [n for n, _ in sc], persisted)


def check_c9():
    root = new_root("c9")
    store = instantiate(BLOB_CLS, root)
    put_bytes(store, PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    put_bytes(store, PAYLOAD, ext=SECOND_EXT, media_type=SECOND_MEDIA)
    digest = hashlib.sha256(PAYLOAD).hexdigest()
    bdir, bfile = locate(root, digest, None)
    if bdir is None:
        return False, "blob dir not found"
    ua = bdir / (digest + UNREL_A)
    ua.write_bytes(UNREL_DATA)
    dl = delete_digest(store, digest)
    e1, v1 = exists_digest(store, digest)
    s1, d1, _ = read_digest(store, digest)
    unrelated_intact = ua.exists() and ua.read_bytes() == UNREL_DATA
    owned_left = sorted(p.name[-10:] for p in bdir.glob(digest + "*"))
    ok = unrelated_intact and v1 is False and s1 in ("FileNotFoundError", "missing")
    return ok, "delete=%s after exists=%s read=%s unrelated_intact=%s owned_left=%s" % (
        dl, v1, s1, unrelated_intact, owned_left)


def check_c10():
    root = new_root("c10")
    store = instantiate(BLOB_CLS, root)
    caller_dir = new_root("c10_caller")
    caller_path = caller_dir / "caller-owned.bin"
    digest = hashlib.sha256(PAYLOAD).hexdigest()
    used = None
    ref = None
    err = ""
    for mname in ("put_known_hash_bytes", "put_bytes", "put_known_hash_file"):
        fn = getattr(store, mname, None)
        if not callable(fn):
            continue
        names, varkw = _named(fn)
        pkey = next((k for k in ("path", "dest_path", "destination", "file_path",
                                 "target_path", "abs_path", "location") if k in names), None)
        if pkey is None:
            continue
        kw = {pkey: str(caller_path)}
        if mname == "put_known_hash_file":
            src = new_root("c10_src") / "src.bin"
            src.write_bytes(PAYLOAD)
            kw["hash"] = digest
            try:
                ref = fn(str(src), **kw)
            except Exception as e:
                err = "%s:%s" % (mname, type(e).__name__)
                continue
        else:
            try:
                ref = fn(PAYLOAD, **kw)
            except Exception as e:
                err = "%s:%s" % (mname, type(e).__name__)
                continue
        used = mname
        break
    if used is None:
        try:
            sigs = str(inspect.signature(store.put_bytes))
            sigs2 = str(inspect.signature(store.put_known_hash_bytes))
        except Exception:
            sigs = sigs2 = "(?)"
        return False, "no caller-path API found (put_bytes%s put_known_hash_bytes%s) %s" % (
            sigs[:60], sigs2[:60], err)
    rp = ref_path(ref)
    stored_at_caller = caller_path.exists() and caller_path.read_bytes() == PAYLOAD
    path_honoured = rp is not None and Path(rp).name == caller_path.name
    dl = delete_digest(store, digest)
    survived = caller_path.exists()
    ok = stored_at_caller and path_honoured and survived
    return ok, "method=%s ref_path=%s stored_at_caller=%s path_honoured=%s after_delete_survived=%s" % (
        used, (rp or "-")[-24:], stored_at_caller, path_honoured, survived)


def check_c11():
    root = new_root("c11")
    store = instantiate(BLOB_CLS, root)
    ref = put_bytes(store, CAS_PAYLOAD, ext=FIRST_EXT, media_type=FIRST_MEDIA)
    digest = ref_hash(ref) or hashlib.sha256(CAS_PAYLOAD).hexdigest()
    bdir, bfile = locate(root, digest, ref)
    if bdir is None:
        return False, "blob file not found"
    ua = bdir / (digest + UNREL_A)
    ua.write_bytes(UNREL_DATA)
    cas, croot = _cas_on(root)
    s1, d1, m1 = read_digest(cas, digest)
    e1, v1 = exists_digest(cas, digest)
    dl = delete_digest(cas, digest)
    unrelated_intact = ua.exists() and ua.read_bytes() == UNREL_DATA
    e2, v2 = exists_digest(cas, digest)
    ok = (s1 == "ok" and d1 == CAS_PAYLOAD) and unrelated_intact
    return ok, "cas=%s read=%s data=%r exists=%s delete=%s unrelated_intact=%s after_exists=%s" % (
        getattr(CAS_CLS, "__name__", None), s1, d1[:20], v1, dl, unrelated_intact, v2)


safe("c1", "The installed openminion package version and the storage backend module/class are recorded as provenance for this acceptance run.",
     check_c1)
safe("c2", "BlobStoreFS exposes the consumer surface (put_bytes/exists/delete) and FileSystemCAS exposes its exists/delete surface.",
     check_c2)
safe("c3", "On BlobStoreFS a stored blob is addressable by digest before deletion (exists True, read returns the payload) and is gone afterwards (exists False, read raises).",
     check_c3)
safe("c4", "On FileSystemCAS a stored blob is addressable by digest before deletion (exists True, read returns the payload) and is gone afterwards (exists False, read raises).",
     check_c4)
safe("c5", "Digest lookup on BlobStoreFS ignores unrelated files that merely share the hash prefix and returns the owned blob instead.",
     check_c5, bug_specific=True)
safe("c6", "Deleting by digest on BlobStoreFS removes the owned blob but leaves unrelated hash-prefix files untouched.",
     check_c6, bug_specific=True)
safe("c7", "Two puts of identical content under different extensions keep two distinct owned blob files in the store.",
     check_c7)
safe("c8", "After a second write of the same content under another extension, the first write's media type (text/plain) is still recorded in the persisted metadata.",
     check_c8, bug_specific=True)
safe("c9", "With two owned siblings present, deleting by digest makes the digest unresolvable while unrelated hash-prefix files stay untouched.",
     check_c9, bug_specific=True)
safe("c10", "A caller-owned BlobRef destination path is honoured by the store and is not removed by a digest delete.",
     check_c10)
safe("c11", "FileSystemCAS digest lookup and deletion exclude unrelated hash-prefix files, leaving them untouched on disk.",
     check_c11, bug_specific=True)
print("DONE")
