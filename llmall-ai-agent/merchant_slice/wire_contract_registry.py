"""Explicit frozen wire contracts for the offline NEXT54 compatibility entry point."""
import ast
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
import json
from pathlib import Path
from types import ModuleType
from urllib.parse import urlsplit
from uuid import UUID
from zipfile import ZipFile

from .c2_authority import C2AuthorityVerifier
from .c2_mock_executor import bind_request
from .marketing_replay_provider import canonical

LEGACY = "next15-legacy-ab.v1"
CANDIDATE = "next17-next21-candidate.v1"
C2 = "next54-c2-marketing.v1"
REGISTRY_VERSION = "wire-contract-registry.v1"
_ENDPOINT = "https://api.deepseek.com/chat/completions"
_MODEL = "deepseek-flash"


class WireContractError(ValueError):
    """Closed errors for the offline contract boundary."""


@dataclass(frozen=True, slots=True)
class Contract:
    version: str
    adapter_version: str
    prompt_version: str
    schema_version: str
    reasoning_effort: str
    authorization_scope: str
    effective_status: str
    adapter_hash: str
    prompt_hash: str
    schema_hash: str
    requests: tuple  # (slot, requestId, input SHA-256, wire SHA-256)

    def record(self):
        return {
            "registryVersion": REGISTRY_VERSION, "contractVersion": self.version,
            "provider": "DeepSeek", "model": _MODEL, "endpoint": _ENDPOINT,
            "adapterVersion": self.adapter_version, "promptVersion": self.prompt_version,
            "schemaVersion": self.schema_version, "reasoningEffort": self.reasoning_effort,
            "wireBodyHash": {slot: wire for slot, _, _, wire in self.requests},
            "authorizationScope": self.authorization_scope,
            "requestSequence": [entry[0] for entry in self.requests],
            "effectiveStatus": self.effective_status,
            "adapterHash": self.adapter_hash, "promptHash": self.prompt_hash,
            "schemaHash": self.schema_hash,
            "requestBindings": {slot: {"requestId": rid, "inputHash": inp}
                                for slot, rid, inp, _ in self.requests},
        }

    @property
    def digest(self):
        return _hash(canonical(self.record()))


_A = ("A", "b3ab26b00888c4f89fe7841946b514ad267b2e81e3694f0aa6a778cf19959a7e",
      "926da5e2fdeafcc7f7df77cffe6198b307bb01e30de0c3d8aa47309823eed6aa")
_B = ("B", "e6f3757440c69b995d6a205d77aed9126f499e34b7cf2c224f39ef2825ee9b09",
      "cdef7475d3513ce3de49d09ba1086bf0b820f0a30fa193a4fe4321952cff4d0e")
_SCHEMA = "9f865254916d0aa7c8738ec5b906bf72ae17d99bf070a911842d95405ad0b004"
_CONTRACTS = (
    Contract(LEGACY, "next15-deepseek-adapter.v1", "wp15-original-prompt.v1",
             "llm-output.wp11a.v1", "high", "WP15_APPROVAL_PIN", "FROZEN_LEGACY",
             "8078d898004d6078c9b8edbb7e1369f5b19eb7dfe814d3024db1079a0fb59097",
             "7b23c51e499b6007ad075594f0e4ea48bc3041594783e1a9fdffb025a903cf4c", _SCHEMA,
             ((*_A, "5e4d6e52dede921234d545de73988f3c6fe378892dd4160c12bd2b277ed3c95f"),
              (*_B, "dbb772f507e2c6e1bfce4d6394ce47f9b1e4b1177a547d5f7e5f56d273dbce77"))),
    Contract(CANDIDATE, "next21-deepseek-adapter.v1", "wp17-compact-prompt.v1",
             "llm-output.wp11a.v1", "low", "NEXT21_CANDIDATE_MOCK_V1", "MOCK_ONLY",
             "70c8e28d3a19bc7f8b09f75a3170b813e3dfe51c985cf7af34165d7c784104c2",
             "61e40f121ae47573621fbf5deb76f63b6452b0c384772112996f76fe23c28af7", _SCHEMA,
             ((*_A, "2efc425f3e91869d40dda762e2240549841ae84db48cb28b5c405c24106126be"),
              (*_B, "112801e13fdc3a1c623b6a8c9eb44c50ebccf602fedd1fb3f0114cff93dfeef9"))),
    Contract(C2, "next54-c2-canonical-wire.v1", "marketing-strategy-prompt.v1",
             "marketing-strategy-output.v1", "omitted_thinking_disabled", "C2_SINGLE_CALL_V1",
             "MOCK_ONLY_PRODUCTION_BLOCKED",
             "8b27a020e9921257db3b621c97a722a9e3c4a62eead323308446351ae22cc240",
             "82760f15c22517553165b5159b1d3c335332bc21c616c9af1b31ca8755dda3a1",
             "e129fcd6681a9195e77267adb28c0b8437a1fd65b7d2316d66b9b1939823946d",
             (("SINGLE", "1c61c2d79007b6ba7972ddf6ffd3026a458768191620f411ab1594aba6921b80",
               "952bf763a0e7ce77f76151f183c4a34afdd20bad083659194705bc4000f5c82b",
               "40e8f3bfdbbc7810ad7c8fe7b226bba85db6b578125fe2c610219ff19353142b"),)),
)
_ARCHIVES = {
    LEGACY: ("1b51267a3b55cc1c2a305a7a3ceff040f35bfec84ca1e14d12de3a2000bdf2b6", ""),
    CANDIDATE: ("a1a380ef6a3945af4e11a0acf68ac90f8fe013e0064b6e39a38a4dc4d76d42a2", "source/"),
}
_WP17 = "0d86ab8631e917fe1275f58f1fa908fab882bc1a1ef3230023efb61704aec2ec"
_C2_REQUEST = "78e6386c1eaa1b32525448b5d4816f7fe61a5cb8a5c7e01211241e88aa6cbd16"


def _hash(data):
    return sha256(data).hexdigest()


def select(version):
    if type(version) is str:
        for contract in _CONTRACTS:
            if contract.version == version:
                return contract
    raise WireContractError("UNKNOWN_WIRE_CONTRACT")


def registry():
    return {"registryVersion": REGISTRY_VERSION,
            "contracts": [dict(c.record(), contractHash=c.digest) for c in _CONTRACTS]}


def _checked_file(path, expected, maximum=12_000_000):
    with Path(path).open("rb") as handle:
        raw = handle.read(maximum + 1)
    if len(raw) > maximum or not compare_digest(_hash(raw), expected):
        raise WireContractError("FROZEN_WIRE_MISMATCH")
    return raw


class _ScopedPrompt:
    def __init__(self, source):
        self.source = source

    def __truediv__(self, name):
        if name != "docs/prompts.json":
            raise WireContractError("FROZEN_WIRE_MISMATCH")
        return self

    def read_text(self, *, encoding):
        return self.source.decode(encoding)


def _archived_code(tree, names):
    module = ast.Module(body=[node for node in tree.body if getattr(node, "name", None) in names],
                        type_ignores=[])
    return compile(module, "<sealed wire contract>", "exec")


@lru_cache(maxsize=4)
def _historical_source(version, path):
    expected, prefix = _ARCHIVES[version]
    with ZipFile(BytesIO(_checked_file(path, expected))) as source:
        members = ("host/deepseek_adapter.py", "host/llm_input.py", "host/llm_contract.py",
                   "docs/prompts.json", "live_authority.py", "config/pilot-scope-ab.v1.json",
                   "inputs/A.request.json", "inputs/B.request.json", "inputs/A.wire.json", "inputs/B.wire.json")
        return {name: source.read(prefix + name) for name in members}


@lru_cache(maxsize=4)
def _historical_encoder(version, path):
    contract = select(version)
    members = _historical_source(version, path)
    if _hash(members["host/deepseek_adapter.py"]) != contract.adapter_hash:
        raise WireContractError("FROZEN_WIRE_MISMATCH")
    schema = ModuleType("c6_wire_schema")
    exec(compile(members["host/llm_contract.py"], "<sealed schema>", "exec"), schema.__dict__)
    input_module = {}
    exec(compile(members["host/llm_input.py"], "<sealed canonical input>", "exec"), input_module)
    dump = input_module["canonical"]
    schema_hash = _hash(dump(schema.ShopReply.model_json_schema()).encode())
    if schema_hash != contract.schema_hash:
        raise WireContractError("FROZEN_WIRE_MISMATCH")
    adapter = next(node for node in ast.parse(members["host/deepseek_adapter.py"]).body
                   if isinstance(node, ast.ClassDef) and node.name == "DeepSeekChatCompletionsAdapter")
    frame = {"json": json, "ROOT": _ScopedPrompt(members["docs/prompts.json"]), "MODEL": _MODEL,
             "ShopReply": schema.ShopReply, "SCHEMA": input_module["SCHEMA"], "canonical": dump}
    exec(_archived_code(adapter, {"encode"}), frame)
    return frame["encode"], schema_hash


@dataclass(frozen=True, slots=True)
class WireSources:
    wp15: Path
    wp17: Path
    wp21: Path
    c2_request: Path


@dataclass(frozen=True, slots=True)
class Wire:
    version: str
    slot: str
    request_id: str
    input_hash: str
    body: bytes


def c2_draft(sources):
    return json.loads(_checked_file(sources.c2_request, _C2_REQUEST))


def encode(version, slot, sources):
    contract = select(version)
    entry = next((row for row in contract.requests if row[0] == slot), None)
    if entry is None:
        raise WireContractError("WIRE_REQUEST_SEQUENCE_REJECTED")
    _, request_id, input_hash, expected = entry
    if version == C2:
        for name, pin in (
            ("c2_mock_executor.py", contract.adapter_hash),
            ("marketing_model_contract.py", contract.schema_hash),
            ("marketing_replay_provider.py", "f448efeb09e75b921230114a97f6eb236d7d10beb509fd95c45ab6eec5a4fd5c"),
        ):
            _checked_file(Path(__file__).with_name(name), pin)
        draft = c2_draft(sources)
        body = canonical(draft["wireBody"])
        binding = bind_request(draft["request"], body, "wire-contract-verification")
        observed = (binding["requestId"], binding["inputHash"], binding["promptHash"])
        if observed != (request_id, input_hash, contract.prompt_hash):
            raise WireContractError("FROZEN_WIRE_MISMATCH")
    else:
        path = str(sources.wp15 if version == LEGACY else sources.wp21)
        members = _historical_source(version, path)
        payload = members[f"inputs/{slot}.request.json"]
        request = json.loads(payload)
        original_encode, _ = _historical_encoder(version, path)
        body = original_encode(None, request, 4096)
        if version == LEGACY:
            witness = members[f"inputs/{slot}.wire.json"]
        else:
            with ZipFile(BytesIO(_checked_file(sources.wp17, _WP17))) as archive:
                witness = archive.read(f"evidence/{slot}.candidate-wire.json")
        if (body != witness or _hash(payload) != input_hash or request["request_id"] != request_id
                or _hash(json.loads(body)["messages"][0]["content"].encode()) != contract.prompt_hash):
            raise WireContractError("FROZEN_WIRE_MISMATCH")
    if _hash(body) != expected:
        raise WireContractError("FROZEN_WIRE_MISMATCH")
    return Wire(version, slot, request_id, input_hash, body)


def approval_hash(version, payload, ledger_path):
    contract = select(version)
    return _hash(b"llmall:wire-contract-registry.v1:offline\x00" +
                 canonical({"contractHash": contract.digest, "contractVersion": version,
                            "authorizationScope": contract.authorization_scope,
                            "ledgerPath": str(Path(ledger_path).resolve()), "native": payload}))


def _legacy_authorize(payload, source, now):
    members = _historical_source(LEGACY, str(source))
    scope = json.loads(members["config/pilot-scope-ab.v1.json"])
    # Compile only the original read-only receipt verifier and its pin type.
    values = {"dataclass": dataclass, "Denied": WireContractError,
              "digest": lambda value: _hash(canonical(value))}
    exec(_archived_code(ast.parse(members["live_authority.py"]), {"ApprovalPin", "verify_receipt"}), values)
    try:
        if set(payload) != {"nativePin", "document"}:
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
        pin = values["ApprovalPin"](payload["nativePin"], "SYNTHETIC_LOOPBACK_APPROVAL")
        decision = values["verify_receipt"](payload["document"], pin, "LOOPBACK_TEST")
        expiry = datetime.fromisoformat(decision["expiresAt"])
        if type(now) is not int or expiry.utcoffset() is None or not 0 < expiry.timestamp() - now <= 86400:
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
        endpoint = urlsplit(decision["endpoint"])
        if (endpoint.scheme not in {"http", "https"} or endpoint.hostname != "127.0.0.1"
                or not endpoint.port or endpoint.path != "/chat/completions" or endpoint.username
                or endpoint.password or endpoint.query or endpoint.fragment):
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
        if (decision.get("mode") != "LOOPBACK_TEST" or decision.get("scenarioOrder") != ["A", "B"]
                or decision.get("scenarioHashes") != scope["scenario_hashes"]
                or decision.get("promptHash") != scope["prompt_hash"]
                or decision.get("schemaHash") != scope["schema_hash"]
                or decision.get("approved") is not True
                or decision.get("authorizationState") != "USER_APPROVED"
                or decision.get("model") != _MODEL
                or type(decision.get("maxRequests")) is not int or decision["maxRequests"] != 2
                or decision.get("maxRetries") != 0
                or decision.get("maxInputTokens") != scope["max_input_tokens"]
                or decision.get("maxOutputTokens") != scope["max_output_tokens"]
                or any(decision.get(flag) is not False for flag in (
                    "REAL_MODEL_CALLS_ENABLED", "REMOTE_ENABLED", "dnsExternalNetworkAuthorized",
                    "httpsEndpointAuthorized", "executionAllowed"))
                or decision.get("credentialReadAuthorized") is not True):
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
    except (KeyError, TypeError, AttributeError, ValueError):
        raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED") from None


def authorize(version, scope, payload, trusted_pin, sources, ledger_path, *, now, c2_verifier=None):
    contract = select(version)
    if type(scope) is not str or scope != contract.authorization_scope or type(payload) is not dict:
        raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
    digest = approval_hash(version, payload, ledger_path)
    # The pin is passed separately by the offline controller and never read from the request.
    if type(trusted_pin) is not str or not compare_digest(digest, trusted_pin):
        raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
    if version == LEGACY:
        _legacy_authorize(payload, sources.wp15, now)
    elif version == CANDIDATE:
        try:
            grant_id, expiry = payload["authorizationId"], payload["expiry"]
            if (type(grant_id) is not str or str(UUID(grant_id)) != grant_id
                    or type(now) is not int or type(expiry) is not int or not 0 < expiry - now <= 86400
                    or payload != {"kind": contract.authorization_scope, "contractHash": contract.digest,
                                   "sequence": ["A", "B"], "execution": "MOCK_ONLY",
                                   "authorizationId": grant_id, "expiry": expiry}):
                raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
        except (KeyError, TypeError, ValueError):
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED") from None
    else:
        if (type(c2_verifier) is not C2AuthorityVerifier or set(payload) != {"receipt", "profile"}):
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
        draft = c2_draft(sources)
        wire = encode(version, "SINGLE", sources)
        context = bind_request(draft["request"], wire.body, payload["profile"])
        c2_verifier.verify(payload["receipt"], context, wire.body, now=now)
    return digest


def verify_wire(wire, body):
    contract = select(wire.version)
    entry = next((row for row in contract.requests if row[0] == wire.slot), None)
    if (entry is None or type(body) is not bytes or body != wire.body
            or entry[1:] != (wire.request_id, wire.input_hash, _hash(body))):
        raise WireContractError("FROZEN_WIRE_MISMATCH")
