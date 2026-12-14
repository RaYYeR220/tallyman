from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import tempfile
from pathlib import Path

PAYLOAD = b"issue-484 acceptance probe payload\n"
FIRST_MEDIA = "text/plain"
SECOND_MEDIA = "application/json"
FIRST_EXT = "txt"
SECOND_EXT = "json"
UNREL_SUFFIX = ".aaa-unrelated"
TMP = Path(tempfile.mkdtemp(prefix="i484-"))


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
            if k in obj:
                return obj[k]
            continue
        v = getattr(obj, k, None)
        if v is not None:
            return v
    return None


def as_path(v):
    if v is None:
        return None
    if isinstance(v, Path):
        return str(v)
    if isinstance(v, str):
        return v
    p = pick(v, "path", "file_path", "filename", "name")
    return str(p) if p is not None else None


def norm(p):
    if not p:
        return None
    try:
        return os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return str(p)


def rel_files(root):
    root = Path(root)
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out.append(p.relative_to(root).as_posix())
    return out


def find_blob(root, digest, ext=None):
    cands = [p for p in Path(root).rglob("*") if p.is_file() and p.name.startswith(digest)]
    if not cands:
        return None
    if ext:
        want = digest + "." + ext
        for p in cands:
            if p.name == want:
                return p
    cands.sort(key=lambda p: (len(p.name), p.name))
    return cands[0]


def read_digest(store, digest):
    fn = getattr(store, "open", None)
    if not callable(fn):
        return "missing", b""
    obj = None
    for args in ((digest,), (digest, "rb")):
        try:
            obj = fn(*args)
            break
        except TypeError:
            continue
        except Exception as e:
            return "exc:%s" % type(e).__name__, b""
    if obj is None:
        return "exc:TypeError", b""
    try:
        if hasattr(obj, "read"):
            data = obj.read()
            try:
                obj.close()
            except Exception:
                pass
        elif isinstance(obj, (bytes, bytearray)):
            data = bytes(obj)
        elif isinstance(obj, str):
            data = obj.encode()
        else:
            return "other", repr(obj)[:60].encode()
    except Exception as e:
        return "exc:%s" % type(e).__name__, b""
    if isinstance(data, str):
        data = data.encode()
    return "ok", data


def exists_of(store, digest):
    fn = getattr(store, "exists", None)
    if not callable(fn):
        return "missing", None
    try:
        return "ok", bool(fn(digest))
    except Exception as e:
        return "exc:%s" % type(e).__name__, None


def verify_of(store, digest):
    fn = getattr(store, "verify", None)
    if not callable(fn):
        return "n/a", None
    try:
        return "ok", repr(fn(digest))[:60]
    except Exception as e:
        return "exc:%s" % type(e).__name__, None


def delete_of(store, digest):
    fn = getattr(store, "delete", None)
    if not callable(fn):
        return "n/a", None
    try:
        return "ok", repr(fn(digest))[:50]
    except Exception as e:
        return "exc:%s" % type(e).__name__, None


def stat_of(store, digest):
    fn = getattr(store, "stat", None)
    if not callable(fn):
        return None
    try:
        return fn(digest)
    except Exception:
        return None


def sidecar_media(root, digest, first_path):
    entries = []
    for p in sorted(Path(root).rglob("*.json")):
        if not p.name.startswith(digest):
            continue
        try:
            data = json.loads(p.read_text())
        except Exception:
            continue
        if isinstance(data, dict):
            mt = pick(data, "media_type", "mediaType", "content_type", "mime_type")
            if mt:
                entries.append((p.name, mt))
    if not entries:
        return None, ""
    if first_path:
        fext = Path(first_path).suffix
        for name, mt in entries:
            if fext and name.endswith(fext + ".json"):
                return mt, name
    return entries[0][1], ",".join("%s=%s" % (n, m) for n, m in entries)


def media_of(store, digest, root, first_path):
    st = stat_of(store, digest)
    if st is not None:
        mt = pick(st, "media_type", "mediaType", "content_type", "mime_type")
        if mt is not None:
            return mt, as_path(st), "api " + repr(st)[:80]
    mt, src = sidecar_media(root, digest, first_path)
    return mt, None, "sidecar " + src


def resolved_path(store, digest):
    cands = []
    pf = getattr(store, "path_for", None)
    if callable(pf):
        for args in ((digest,), (digest, FIRST_EXT)):
            try:
                r = pf(*args)
            except Exception:
                continue
            p = as_path(r)
            if p:
                cands.append(p)
    st = stat_of(store, digest)
    if st is not None:
        p = as_path(st)
        if p:
            cands.append(p)
    for p in cands:
        try:
            if Path(p).is_file():
                return p
        except Exception:
            continue
    return cands[0] if cands else None


def digest_of(ref):
    return pick(ref, "hash", "sha256", "digest")


def make_store(root):
    from openminion.modules.storage.backends.blob_store import BlobStoreFS

    return BlobStoreFS(root)


def find_cas_class():
    for modname in (
        "openminion.modules.artifact.storage.fs_cas",
        "openminion.modules.artifact.storage",
    ):
        try:
            mod = importlib.import_module(modname)
        except Exception:
            continue
        for name in dir(mod):
            if "CAS" not in name.upper():
                continue
            obj = getattr(mod, name)
            if isinstance(obj, type):
                return obj
    return None


def cas_delete(cas, digest):
    for attr in ("delete", "delete_blob", "remove", "unlink"):
        fn = getattr(cas, attr, None)
        if callable(fn):
            try:
                return "ok:" + attr, repr(fn(digest))[:40]
            except Exception as e:
                return "exc:%s" % type(e).__name__, None
    core = getattr(cas, "_core", None)
    if core is not None:
        fn = getattr(core, "delete", None)
        if callable(fn):
            try:
                return "ok:_core.delete", repr(fn(digest))[:40]
            except Exception as e:
                return "exc:%s" % type(e).__name__, None
    return "n/a", None


def c1_provenance():
    import openminion
    from openminion.base.version import OPENMINION_VERSION
    from openminion.modules.storage.backends import blob_store as bsm
    import openminion.modules.artifact.storage.fs_cas as fsm

    try:
        dist = importlib.metadata.version("openminion")
    except Exception:
        dist = "?"
    bs = inspect.getsourcefile(bsm) or "?"
    cas = inspect.getsourcefile(fsm) or "?"
    return True, "pkg=%s ver=%s attr=%s | blob_store=%s | fs_cas=%s" % (
        dist, OPENMINION_VERSION, getattr(openminion, "__version__", "?"), bs, cas)


def c2_api():
    from openminion.modules.storage.backends.blob_store import BlobStoreFS
    import openminion.modules.artifact.storage.fs_cas as fsm

    names = sorted(n for n in dir(BlobStoreFS) if not n.startswith("_"))
    casnames = sorted(n for n in dir(fsm) if not n.startswith("_"))
    return True, "BS=%s | CASMOD=%s" % (",".join(names), ",".join(casnames))


def c3_first_blob_file():
    root = TMP / "C3"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    p = as_path(ref) or as_path(find_blob(root, h))
    ok = False
    obs = "no blob path"
    if p:
        pp = Path(p)
        ok = pp.is_file() and pp.read_bytes() == PAYLOAD
        obs = "path=%s bytes_match=%s files=%s" % (pp.name[:24], ok, rel_files(root))
    else:
        obs = "h=%s files=%s" % (h[:12], rel_files(root))
    return ok, obs


def c4_first_write_metadata():
    root = TMP / "C4"
    store = make_store(root)
    ref1 = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref1)
    first_path = as_path(ref1)
    try:
        ref2 = store.put_bytes(PAYLOAD, media_type=SECOND_MEDIA, ext=SECOND_EXT)
        second = "accepted path=%s media=%s" % (
            Path(as_path(ref2)).name[:20] if as_path(ref2) else "?",
            pick(ref2, "media_type", "mediaType"))
    except Exception as e:
        second = "rejected %s: %s" % (type(e).__name__, e)
    mt, spath, src = media_of(store, h, root, first_path)
    ok = (mt == FIRST_MEDIA)
    return ok, "media=%r (want %r) | %s | second=%s | files=%s" % (
        mt, FIRST_MEDIA, src, second, rel_files(root))


def c5_digest_addressable():
    root = TMP / "C5"
    store = make_store(root)
    ref1 = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref1)
    first_path = as_path(ref1)
    try:
        store.put_bytes(PAYLOAD, media_type=SECOND_MEDIA, ext=SECOND_EXT)
    except Exception:
        pass
    rp = resolved_path(store, h)
    state, data = read_digest(store, h)
    same = norm(rp) == norm(first_path)
    ok = bool(same and state == "ok" and data == PAYLOAD)
    return ok, "resolved=%s first_write=%s same=%s read=%s bytes_ok=%s files=%s" % (
        Path(rp).name if rp else None,
        Path(first_path).name if first_path else None,
        same, state, data == PAYLOAD, rel_files(root))


def c6_unrelated_lookup():
    root = TMP / "C6"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    bf = find_blob(root, h, FIRST_EXT) or find_blob(root, h)
    if bf is None:
        return False, "no blob file for %s files=%s" % (h[:12], rel_files(root))
    unrel = bf.parent / (h + UNREL_SUFFIX)
    unrel.write_bytes(b"unrelated-payload")
    state, data = read_digest(store, h)
    ok = (state == "ok" and data == PAYLOAD)
    return ok, "read=%s data=%r unrelated_file=%s | files=%s" % (
        state, data[:32], unrel.name[:24], rel_files(root))


def c7_unrelated_delete():
    root = TMP / "C7"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    bf = find_blob(root, h, FIRST_EXT) or find_blob(root, h)
    if bf is None:
        return False, "no blob file for %s" % h[:12]
    unrel = bf.parent / (h + UNREL_SUFFIX)
    unrel.write_bytes(b"unrelated-payload")
    dl = delete_of(store, h)
    intact = unrel.exists() and unrel.read_bytes() == b"unrelated-payload"
    ok = bool(intact)
    return ok, "unrelated_intact=%s delete=%s | owned_blob_exists=%s files=%s" % (
        intact, dl[0], bf.exists(), rel_files(root))


def c8_blobstorefs_lifecycle():
    root = TMP / "C8"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    ex1 = exists_of(store, h)
    rd1 = read_digest(store, h)
    vf1 = verify_of(store, h)
    dl = delete_of(store, h)
    ex2 = exists_of(store, h)
    rd2 = read_digest(store, h)
    vf2 = verify_of(store, h)
    ok = (ex1 == ("ok", True) and rd1[0] == "ok" and rd1[1] == PAYLOAD
          and ex2 == ("ok", False) and not (rd2[0] == "ok" and rd2[1] == PAYLOAD))
    return ok, "before exists=%s read=%s verify=%s | delete=%s | after exists=%s read=%s verify=%s" % (
        ex1[1], rd1[0], vf1[1], dl[0], ex2[1], rd2[0], vf2[1])


def c9_cas_lifecycle():
    cls = find_cas_class()
    if cls is None:
        return False, "no FileSystemCAS class found"
    root = TMP / "C9"
    cas = cls(root)
    digest = hashlib.sha256(PAYLOAD).hexdigest()
    try:
        cas.put_bytes(digest, PAYLOAD)
    except Exception as e:
        return False, "cas put_bytes failed %s: %s" % (type(e).__name__, e)
    ex1 = exists_of(cas, digest)
    rd1 = read_digest(cas, digest)
    dl = cas_delete(cas, digest)
    ex2 = exists_of(cas, digest)
    rd2 = read_digest(cas, digest)
    ok = (ex1 == ("ok", True) and rd1[0] == "ok" and rd1[1] == PAYLOAD
          and ex2 == ("ok", False) and not (rd2[0] == "ok" and rd2[1] == PAYLOAD))
    return ok, "cas=%s before exists=%s read=%s | delete=%s | after exists=%s read=%s files=%s" % (
        cls.__name__, ex1[1], rd1[0], dl[0], ex2[1], rd2[0], rel_files(root))


def c10_caller_owned_path():
    root = TMP / "C10"
    store = make_store(root)
    caller = TMP / "caller-owned.txt"
    caller.write_bytes(PAYLOAD)
    try:
        ref = store.put_file(caller, media_type=FIRST_MEDIA)
    except Exception as e:
        return False, "put_file failed %s: %s" % (type(e).__name__, e)
    h = digest_of(ref)
    refpath = as_path(ref)
    dl = delete_of(store, h)
    survived = caller.exists() and caller.read_bytes() == PAYLOAD
    ok = bool(survived)
    return ok, "caller_survived=%s ref_path=%s delete=%s files=%s" % (
        survived, Path(refpath).name if refpath else None, dl[0], rel_files(root))


def c11_owned_siblings():
    root = TMP / "C11"
    store = make_store(root)
    ref1 = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref1)
    first_path = as_path(ref1)
    before = rel_files(root)
    try:
        store.put_bytes(PAYLOAD, media_type=SECOND_MEDIA, ext=SECOND_EXT)
    except Exception:
        pass
    after = rel_files(root)
    ok = False
    if first_path:
        pp = Path(first_path)
        ok = pp.is_file() and pp.read_bytes() == PAYLOAD
    return ok, "first_blob_kept=%s | before=%s after=%s" % (ok, before, after)


safe("c1", "The installed openminion package version and the provenance of the blob store implementation exercised by this probe are recorded.", c1_provenance)
safe("c2", "The consumer storage API exercised here (BlobStoreFS and the filesystem CAS) is present in the installed openminion package.", c2_api)
safe("c3", "The first write of content creates a content-addressed blob file under the store root whose bytes match the stored payload.", c3_first_blob_file)
safe("c4", "A second write of identical content under a different extension does not overwrite the first write's metadata: the digest still reports the first write's media type.", c4_first_write_metadata, bug_specific=True)
safe("c5", "Digest lookup stays content-addressable after two extensions of the same content: it resolves to the first write's blob file and returns its bytes.", c5_digest_addressable, bug_specific=True)
safe("c6", "A file that merely shares the hash prefix is not returned by a digest lookup: reading the digest yields the stored blob's own bytes.", c6_unrelated_lookup, bug_specific=True)
safe("c7", "A file that merely shares the hash prefix is not deleted by a digest deletion: it remains untouched on disk.", c7_unrelated_delete, bug_specific=True)
safe("c8", "The BlobStoreFS consumer path resolves exists/read/verify before deletion and reports the digest as absent and unreadable after deletion.", c8_blobstorefs_lifecycle, bug_specific=True)
safe("c9", "The FileSystemCAS consumer path resolves exists/read before deletion and reports the digest as absent and unreadable after deletion.", c9_cas_lifecycle)
safe("c10", "A caller-owned file referenced by a BlobRef path survives a digest deletion of the store.", c10_caller_owned_path)
safe("c11", "Storing identical content under a second extension keeps the first write's blob file and its bytes on disk (legacy owned siblings retained).", c11_owned_siblings)

print("DONE")
