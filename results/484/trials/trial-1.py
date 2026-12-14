from __future__ import annotations

import hashlib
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
UNRELATED_SUFFIX = ".aaa-unrelated"

TMP = Path(tempfile.mkdtemp(prefix="i484-"))


def emit(cid, claim, passed, observed, bug_specific=False, scope="here"):
    rec = {
        "id": cid,
        "claim": claim,
        "pass": bool(passed),
        "observed": str(observed)[:300],
        "bug_specific": bool(bug_specific),
        "scope": scope,
    }
    print("CHECK " + json.dumps(rec), flush=True)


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
        if isinstance(obj, dict) and k in obj:
            return obj[k]
        try:
            return getattr(obj, k)
        except Exception:
            continue
    return None


def call_any(obj, names, *args):
    errs = []
    for n in names:
        f = getattr(obj, n, None)
        if not callable(f):
            continue
        try:
            return True, f(*args)
        except TypeError as e:
            errs.append("%s TypeError: %s" % (n, e))
            continue
        except Exception as e:
            return True, e
    return False, ("; ".join(errs) or ("missing " + ",".join(names)))


def read_digest(store, digest):
    for n in ("get_bytes", "read_bytes", "fetch_bytes", "read", "get", "open"):
        f = getattr(store, n, None)
        if not callable(f):
            continue
        try:
            r = f(digest)
        except TypeError:
            continue
        except Exception as e:
            return "exc", "%s: %s: %s" % (n, type(e).__name__, e)
        if isinstance(r, (bytes, bytearray)):
            return "ok", bytes(r)
        if hasattr(r, "read"):
            try:
                return "ok", r.read()
            except Exception as e:
                return "exc", "%s.read %s: %s" % (n, type(e).__name__, e)
        if isinstance(r, str):
            return "ok", r.encode()
        if r is None:
            return "ok", b""
        return "ok", repr(r)
    return "missing", "no read method"


def tree(root):
    out = []
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            out.append(str(p.relative_to(Path(root))))
    return out


def make_store(root):
    from openminion.modules.storage.backends.blob_store import BlobStoreFS

    return BlobStoreFS(root)


def digest_of(ref):
    return pick(ref, "hash", "sha256", "digest")


def blob_file(root, h):
    cands = [Path(root) / rel for rel in tree(root) if rel.split("/")[-1].startswith(h)]
    if not cands:
        return None
    cands.sort(key=lambda p: (len(p.name), p.name))
    return cands[0]


def sidecars(root, h):
    outs = []
    for rel in tree(root):
        if rel.endswith(".json"):
            txt = (Path(root) / rel).read_text(errors="replace")
            outs.append("%s=%s" % (rel, txt[:110]))
    return " | ".join(outs)[:240]


# ---------------------------------------------------------------- checks

def c1_provenance():
    import openminion
    from openminion.base.version import OPENMINION_VERSION
    from openminion.modules.storage.backends import blob_store as bsm
    import openminion.modules.artifact.storage.fs_cas as fsm

    bs_src = inspect.getsourcefile(bsm)
    cas_src = inspect.getsourcefile(fsm)
    ok = bool(OPENMINION_VERSION) and bs_src and cas_src
    return ok, "openminion=%s ver_attr=%s blob_store=%s fs_cas=%s" % (
        OPENMINION_VERSION,
        getattr(openminion, "__version__", "?"),
        bs_src,
        cas_src,
    )


def c2_api_surface():
    from openminion.modules.storage.backends.blob_store import BlobStoreFS
    import openminion.modules.artifact.storage.fs_cas as fsm

    store_methods = sorted(n for n in dir(BlobStoreFS) if not n.startswith("_"))
    cas_names = sorted(n for n in dir(fsm) if not n.startswith("_"))
    from openminion.modules.storage.models import BlobRef

    ref_fields = sorted(pick(BlobRef, "__dataclass_fields__", {}).keys()) if pick(BlobRef, "__dataclass_fields__", None) else dir(BlobRef)
    return True, "BlobStoreFS=[%s] fs_cas=[%s] BlobRef=[%s]" % (
        ",".join(store_methods),
        ",".join(cas_names),
        ",".join([f for f in ref_fields if not f.startswith("_")][:18]),
    )


def c3_first_write_metadata():
    root = TMP / "A"
    store = make_store(root)
    ref1 = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref1)
    try:
        ref2 = store.put_bytes(PAYLOAD, media_type=SECOND_MEDIA, ext=SECOND_EXT)
        second = "accepted path=%s" % pick(ref2, "path", "file_path", "name")
    except Exception as e:
        second = "rejected %s: %s" % (type(e).__name__, e)
    found, res = call_any(store, ("stat", "stat_blob", "get_meta", "get_metadata"), h)
    mt = pick(res, "media_type", "mediaType", "content_type", "mime_type")
    spath = pick(res, "path", "file_path", "filename", "name")
    if mt is None:
        mt = "sidecars{" + sidecars(root, h) + "}"
    ok = (mt == FIRST_MEDIA)
    return ok, "h=%s second_put=%s stat_media=%r stat_path=%r" % (h, second, mt, spath)


def c4_lookup_excludes_unrelated():
    root = TMP / "B"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    bf = blob_file(root, h)
    if bf is None:
        return False, "no blob file found for %s (files=%s)" % (h, tree(root))
    unrel = bf.parent / (h + UNRELATED_SUFFIX)
    unrel.write_bytes(b"unrelated-payload")
    state, val = read_digest(store, h)
    ok = (state == "ok" and val == PAYLOAD)
    return ok, "read_by_digest=%s %r (unrelated file %s holds unrelated-payload)" % (state, val, unrel.name[:12])


def c5_delete_keeps_unrelated():
    root = TMP / "C"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    bf = blob_file(root, h)
    if bf is None:
        return False, "no blob file found for %s" % h
    unrel = bf.parent / (h + UNRELATED_SUFFIX)
    unrel.write_bytes(b"unrelated-payload")
    found, res = call_any(store, ("delete", "delete_blob", "remove"), h)
    still = unrel.exists()
    content = unrel.read_text() if still else "<deleted>"
    ok = still and content == "unrelated-payload"
    return ok, "delete->%r unrelated_present=%s content=%r files=%s" % (
        pick(res, "__bool__") if isinstance(res, bool) else repr(res)[:40],
        still,
        content[:40],
        tree(root),
    )


def c6_blobstorefs_consumer_path():
    root = TMP / "D"
    store = make_store(root)
    ref = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref)
    ex_before = call_any(store, ("exists", "has", "contains"), h)
    rd_before = read_digest(store, h)
    ver_before = call_any(store, ("verify", "verify_hash"), h)
    found, res = call_any(store, ("delete", "delete_blob", "remove"), h)
    ex_after = call_any(store, ("exists", "has", "contains"), h)
    rd_after = read_digest(store, h)
    ver_after = call_any(store, ("verify", "verify_hash"), h)
    ok = (
        ex_before[0] and ex_before[1] is True
        and rd_before[0] == "ok" and rd_before[1] == PAYLOAD
        and ex_after[0] and ex_after[1] is False
        and not (rd_after[0] == "ok" and rd_after[1] == PAYLOAD)
    )
    return ok, "before exists=%r read=%s verify=%r | after exists=%r read=%s verify=%r files=%s" % (
        ex_before[1],
        rd_before[0],
        repr(ver_before[1])[:40],
        ex_after[1],
        rd_after[0],
        repr(ver_after[1])[:40],
        tree(root),
    )


def c7_cas_consumer_path():
    import openminion.modules.artifact.storage.fs_cas as fsm

    cls = None
    for name in ("FileSystemCASBlobStore", "FileSystemCAS", "CASBlobStore"):
        if hasattr(fsm, name):
            cls = getattr(fsm, name)
            break
    if cls is None:
        return False, "no FileSystemCAS class in fs_cas"
    root = TMP / "E"
    cas = cls(root)
    digest = hashlib.sha256(PAYLOAD).hexdigest()
    try:
        cas.put_bytes(digest, PAYLOAD)
    except Exception as e:
        return False, "put_bytes failed %s: %s" % (type(e).__name__, e)
    ex_before = call_any(cas, ("exists", "has", "contains"), digest)
    rd_before = read_digest(cas, digest)
    found, res = call_any(cas, ("delete", "delete_blob", "remove"), digest)
    ex_after = call_any(cas, ("exists", "has", "contains"), digest)
    rd_after = read_digest(cas, digest)
    ok = (
        ex_before[0] and ex_before[1] is True
        and rd_before[0] == "ok" and rd_before[1] == PAYLOAD
        and ex_after[0] and ex_after[1] is False
        and not (rd_after[0] == "ok" and rd_after[1] == PAYLOAD)
    )
    return ok, "cas=%s before exists=%r read=%s | after exists=%r read=%s files=%s" % (
        cls.__name__,
        ex_before[1],
        rd_before[0],
        ex_after[1],
        rd_after[0],
        tree(root),
    )


def c8_owned_siblings():
    root = TMP / "F"
    store = make_store(root)
    ref1 = store.put_bytes(PAYLOAD, media_type=FIRST_MEDIA, ext=FIRST_EXT)
    h = digest_of(ref1)
    try:
        store.put_bytes(PAYLOAD, media_type=SECOND_MEDIA, ext=SECOND_EXT)
        second = "accepted"
    except Exception as e:
        second = "rejected %s" % type(e).__name__
    before = tree(root)
    side = sidecars(root, h)
    found, res = call_any(store, ("delete", "delete_blob", "remove"), h)
    after = tree(root)
    return True, "second=%s files_before=%s sidecars=%s | after_delete=%s" % (second, before, side, after)


def c9_caller_owned_path():
    root = TMP / "G"
    store = make_store(root)
    caller = TMP / "caller-owned.txt"
    caller.write_bytes(PAYLOAD)
    try:
        ref = store.put_file(caller, media_type=FIRST_MEDIA)
    except Exception as e:
        return False, "put_file failed %s: %s" % (type(e).__name__, e)
    h = digest_of(ref)
    rpath = pick(ref, "path", "file_path", "filename", "name")
    call_any(store, ("delete", "delete_blob", "remove"), h)
    ok = caller.exists() and caller.read_bytes() == PAYLOAD
    return ok, "ref_path=%r caller_file_survives_delete=%s files=%s" % (rpath, caller.exists(), tree(root))


safe("c1", "The installed openminion package version and the provenance of the blob store implementation under test are recorded.", c1_provenance)
safe("c2", "The consumer storage API exercised by this probe (BlobStoreFS and the filesystem CAS) is present in the installed package.", c2_api_surface)
safe("c3", "Metadata of the first write of identical content is retained: stat/digest lookup reports the first write's media type, not the later extension's.", c3_first_write_metadata, bug_specific=True)
safe("c4", "A digest lookup returns the stored blob's own bytes and never an unrelated file that merely shares the hash prefix.", c4_lookup_excludes_unrelated, bug_specific=True)
safe("c5", "Deleting by digest does not remove an unrelated file that merely shares the hash prefix.", c5_delete_keeps_unrelated, bug_specific=True)
safe("c6", "The BlobStoreFS consumer path resolves exists/read/verify before deletion and reports the digest as absent after deletion.", c6_blobstorefs_consumer_path, bug_specific=True)
safe("c7", "The filesystem CAS consumer path resolves exists/read before deletion and reports the digest as absent after deletion.", c7_cas_consumer_path)
safe("c8", "The on-disk blob and sidecar layout for one digest stored under two extensions is recorded, together with what remains after deletion.", c8_owned_siblings)
safe("c9", "A caller-owned file referenced by a BlobRef path is retained when the digest is deleted from the store.", c9_caller_owned_path)

print("DONE")
