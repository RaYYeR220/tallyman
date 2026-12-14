import ast, importlib, json, os, re, sys, types


def clip(t, n=290):
    return " ".join(str(t).split())[:n]


def emit(cid, text):
    s = str(text)
    if not s.strip():
        print("CHECK " + json.dumps({"id": cid, "claim": "dump", "pass": True, "observed": "(empty)",
                                     "bug_specific": False, "scope": "here"}), flush=True)
        return
    for chunk in [s[j:j + 290] for j in range(0, len(s), 290)]:
        print("CHECK " + json.dumps({"id": cid, "claim": "dump", "pass": True, "observed": chunk,
                                     "bug_specific": False, "scope": "here"}), flush=True)


def install_stubs():
    try:
        import web3  # noqa
        return "real web3 present"
    except Exception:
        pass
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
    ea = types.ModuleType("eth_account")

    class Account:
        @classmethod
        def from_key(cls, key):
            raise RuntimeError("stub eth_account")

    ea.Account = Account
    sys.modules["eth_account"] = ea
    eabi = types.ModuleType("eth_abi")
    eabi.encode = lambda *a, **k: b""
    eabi.decode = lambda *a, **k: ()
    eabi.is_encodable = lambda *a, **k: True
    eabi.is_decodable = lambda *a, **k: True
    sys.modules["eth_abi"] = eabi
    eu = types.ModuleType("eth_utils")
    eu.to_bytes = lambda *a, **k: b""
    eu.to_hex = lambda *a, **k: "0x"
    eu.to_int = lambda x: int(x)
    eu.is_hex = lambda x: False
    sys.modules["eth_utils"] = eu
    et = types.ModuleType("eth_typing")
    et.ChainId = int
    et.Address = str
    et.HexAddress = str
    et.ContractAddress = str
    et.TxHash = str
    et.BlockIdentifier = object
    et.ENS = str
    sys.modules["eth_typing"] = et
    return "stubbed"


emit("s00", install_stubs())

rt = importlib.import_module("openminion.tools.blockchain.runtime")
path = rt.__file__
src = open(path, encoding="utf-8").read()
lines = src.splitlines()
tree = ast.parse(src)
defs = []
for n in tree.body:
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        defs.append(f"{n.name}@{n.lineno}")
emit("s01", "module defs: " + " ".join(defs))

pkg_dir = os.path.dirname(path)
envnames = set()
for fn in os.listdir(pkg_dir):
    if fn.endswith(".py"):
        try:
            txt = open(os.path.join(pkg_dir, fn), encoding="utf-8").read()
        except Exception:
            continue
        envnames.update(re.findall(r"OPENMINION_[A-Z0-9_]+", txt))
emit("s02", "env names: " + " ".join(sorted(envnames)))


def seg(a, b):
    out = []
    for i in range(a - 1, min(b, len(lines))):
        s = lines[i].rstrip()
        if not s.strip():
            continue
        out.append(f"{i + 1}| {s.strip()}")
    return "\n".join(out)


emit("s10", seg(20, 105))
emit("s20", seg(240, 305))
emit("s30", seg(570, 620))
print("DONE")
