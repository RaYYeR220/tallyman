import importlib, importlib.metadata as md, inspect, json, os, platform, re, sys, types

LIMIT = 300


def clip(t):
    return " ".join(str(t).split())[:LIMIT]


def emit(cid, claim, fn):
    try:
        ok, observed = True, fn()
    except Exception as exc:
        ok, observed = False, f"{type(exc).__name__}: {exc}"
    print("CHECK " + json.dumps({"id": cid, "claim": claim, "pass": bool(ok),
                                 "observed": clip(observed), "bug_specific": False,
                                 "scope": "here"}, ensure_ascii=False))


DEPS = {}


def probe_deps():
    for mod in ("web3", "eth_account", "eth_abi", "eth_utils", "eth_typing"):
        try:
            m = importlib.import_module(mod)
            DEPS[mod] = "ok:" + str(getattr(m, "__version__", "?"))
        except Exception as exc:
            DEPS[mod] = "MISSING:" + type(exc).__name__
    return "; ".join(f"{k}={v}" for k, v in DEPS.items())


emit("d1", "package version and platform",
     lambda: f"openminion={md.version('openminion')} py={platform.python_version()} plat={platform.system()}/{platform.machine()}")
emit("d2", "optional blockchain dependency availability", probe_deps)


def install_stubs():
    made = []
    if not DEPS.get("web3", "").startswith("ok"):
        web3 = types.ModuleType("web3")
        exceptions = types.ModuleType("web3.exceptions")

        class Web3Exception(Exception):
            pass

        class Web3RPCError(Web3Exception):
            pass

        exceptions.Web3Exception = Web3Exception
        exceptions.Web3RPCError = Web3RPCError
        exceptions.BlockNotFound = Web3Exception
        web3.exceptions = exceptions
        providers = types.ModuleType("web3.providers")
        base = types.ModuleType("web3.providers.base")

        class JSONBaseProvider:
            def __init__(self, *a, **k):
                pass

        class HTTPProvider(JSONBaseProvider):
            def __init__(self, endpoint_uri=None, **k):
                self.endpoint_uri = endpoint_uri

        base.JSONBaseProvider = JSONBaseProvider
        base.HTTPProvider = HTTPProvider
        providers.base = base
        web3.providers = providers

        class Web3:
            def __init__(self, provider=None, **k):
                self.provider = provider

        web3.Web3 = Web3
        web3.HTTPProvider = HTTPProvider
        web3.Web3Exception = Web3Exception
        web3.contract = types.ModuleType("web3.contract")
        sys.modules["web3"] = web3
        sys.modules["web3.exceptions"] = exceptions
        sys.modules["web3.providers"] = providers
        sys.modules["web3.providers.base"] = base
        made.append("web3")
    if not DEPS.get("eth_account", "").startswith("ok"):
        ea = types.ModuleType("eth_account")

        class Account:
            @classmethod
            def from_key(cls, key):
                raise RuntimeError("stub eth_account")

        ea.Account = Account
        sys.modules["eth_account"] = ea
        made.append("eth_account")
    if not DEPS.get("eth_abi", "").startswith("ok"):
        ea = types.ModuleType("eth_abi")
        ea.encode = lambda *a, **k: b""
        ea.decode = lambda *a, **k: ()
        ea.is_encodable = lambda *a, **k: True
        ea.is_decodable = lambda *a, **k: True
        sys.modules["eth_abi"] = ea
        made.append("eth_abi")
    if not DEPS.get("eth_utils", "").startswith("ok"):
        eu = types.ModuleType("eth_utils")
        eu.to_bytes = lambda *a, **k: b""
        eu.to_hex = lambda *a, **k: "0x"
        eu.to_int = lambda x: int(x)
        eu.is_hex = lambda x: False
        sys.modules["eth_utils"] = eu
        made.append("eth_utils")
    return "stubbed:" + ",".join(made) if made else "no stubs needed"


emit("d3", "optional dependency stubs installed when extras are absent", install_stubs)

RT = None


def load_runtime():
    global RT
    tries = []
    for strategy in ("direct", "stub"):
        try:
            if strategy == "direct":
                rt = importlib.import_module("openminion.tools.blockchain.runtime")
            else:
                import openminion.tools as otools
                pkg = types.ModuleType("openminion.tools.blockchain")
                pkg.__path__ = [os.path.join(os.path.dirname(otools.__file__), "blockchain")]
                sys.modules["openminion.tools.blockchain"] = pkg
                rt = importlib.import_module("openminion.tools.blockchain.runtime")
            RT = rt
            return f"ok via {strategy}"
        except Exception as exc:
            tries.append(f"{strategy}:{type(exc).__name__}:{str(exc)[:100]}")
    raise ImportError(" | ".join(tries))


emit("d4", "runtime module importable", load_runtime)


def names_of(mod):
    return sorted(n for n in dir(mod) if not n.startswith("__"))


def with_rt(fn):
    def inner():
        rt = RT if RT is not None else load_runtime() and RT
        return fn(rt)
    return inner


emit("d5", "runtime module member names", with_rt(lambda rt: ", ".join(names_of(rt))))


def sig(obj):
    return f"{getattr(obj, '__name__', obj)}{inspect.signature(obj)}"


emit("d6", "prepare_transaction signature", with_rt(lambda rt: sig(rt.prepare_transaction)))
emit("d7", "_build_prepared_transaction signature",
     with_rt(lambda rt: sig(getattr(rt, "_build_prepared_transaction", None))))
emit("d8", "preparation_digest signature",
     with_rt(lambda rt: sig(getattr(rt, "preparation_digest", None))))


def src_head(obj, n=280):
    s = inspect.getsource(obj)
    return s[:n]


emit("d9", "prepare_transaction source head",
     with_rt(lambda rt: src_head(rt.prepare_transaction)))
emit("d10", "_build_prepared_transaction source head",
     with_rt(lambda rt: src_head(getattr(rt, "_build_prepared_transaction", None))))
emit("d11", "_pending_nonce source",
     with_rt(lambda rt: src_head(getattr(rt, "_pending_nonce", None))))


def send_names(rt):
    pat = re.compile(r"send|sign|submit|authoriz|grant|receipt|session|prepare", re.I)
    return ", ".join(n for n in names_of(rt) if pat.search(n))


emit("d12", "runtime members related to send/sign/authorization", with_rt(send_names))


def sig_of_names(rt, pat):
    out = []
    for n in names_of(rt):
        if re.search(pat, n, re.I):
            o = getattr(rt, n)
            try:
                out.append(sig(o))
            except Exception:
                out.append(n)
    return "; ".join(out)


emit("d13", "signatures of send/sign/prepare members",
     with_rt(lambda rt: sig_of_names(rt, r"send|sign|prepare")))


class StubEth:
    def __init__(self, nonce_result):
        self.nonce_result = nonce_result
        self.calls = []

    def get_transaction_count(self, sender, block=None):
        self.calls.append(("get_transaction_count", sender, block))
        return self.nonce_result


class StubWeb3:
    def __init__(self, nonce_result):
        self.eth = StubEth(nonce_result)


def pending_probe(value):
    def run():
        rt = RT if RT is not None else load_runtime() and RT
        fn = getattr(rt, "_pending_nonce", None)
        if fn is None:
            raise AttributeError("_pending_nonce absent in runtime module")
        client = StubWeb3(value)
        try:
            out = fn(client, "0x" + "11" * 20)
            return f"returned {out!r} ({type(out).__name__})"
        except Exception as exc:
            op = getattr(exc, "operation", None)
            return f"raised {type(exc).__name__} operation={op} msg={str(exc)[:60]}"
    return run


emit("d14", "_pending_nonce with valid int 9", pending_probe(9))
emit("d15", "_pending_nonce with valid zero 0", pending_probe(0))
emit("d16", "_pending_nonce with bool True", pending_probe(True))
emit("d17", "_pending_nonce with float 1.75", pending_probe(1.75))
emit("d18", "_pending_nonce with None", pending_probe(None))
emit("d19", "_pending_nonce with negative -1", pending_probe(-1))
emit("d20", "_pending_nonce with str '0x1'", pending_probe("0x1"))


def schemas_probe():
    mod = importlib.import_module("openminion.tools.blockchain.schemas")
    return ", ".join(names_of(mod))


emit("d21", "schemas module members", schemas_probe)


def result_fields():
    mod = importlib.import_module("openminion.tools.blockchain.schemas")
    cls = getattr(mod, "PreparedTransactionResult", None)
    if cls is None:
        return "PreparedTransactionResult absent"
    fields = getattr(cls, "model_fields", None)
    if fields:
        return ", ".join(f"{k}:{str(v.annotation)[:40]}" for k, v in fields.items())
    return ", ".join(sorted(n for n in dir(cls) if not n.startswith("_")))


emit("d22", "PreparedTransactionResult fields", result_fields)


def preparations_probe():
    mod = importlib.import_module("openminion.tools.blockchain.preparations")
    out = []
    for n in names_of(mod):
        o = getattr(mod, n)
        try:
            out.append(sig(o))
        except Exception:
            out.append(n)
    return "; ".join(out)


emit("d23", "preparations module members and signatures", preparations_probe)


def config_probe():
    mod = importlib.import_module("openminion.tools.blockchain.config")
    fn = getattr(mod, "resolve_blockchain_config", None)
    return f"{sig(fn)} || {inspect.getsource(fn)[:200]}"


emit("d24", "resolve_blockchain_config signature and source", config_probe)


def digest_source():
    mod = importlib.import_module("openminion.tools.blockchain.transaction_schemas")
    fn = getattr(mod, "preparation_digest", None)
    return inspect.getsource(fn)[:280]


emit("d25", "preparation_digest source", digest_source)


def nonce_callers(rt):
    out = []
    for n in names_of(rt):
        o = getattr(rt, n)
        if not callable(o):
            continue
        try:
            s = inspect.getsource(o)
        except Exception:
            continue
        if "get_transaction_count" in s:
            try:
                out.append(sig(o))
            except Exception:
                out.append(n)
    return "; ".join(out) or "none"


emit("d26", "runtime members that call get_transaction_count", with_rt(nonce_callers))


def client_and_env():
    import openminion.base.config.env as envmod
    fn = getattr(envmod, "EnvironmentConfig", None)
    return f"{sig(fn)}"


emit("d27", "EnvironmentConfig signature", client_and_env)

print("DONE")
