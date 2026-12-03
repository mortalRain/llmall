"""Single-call approval and one-use synthetic credential access for offline C3."""
import ctypes
import functools
from hashlib import sha256
import json
import platform
from pathlib import Path
import re
import sys
from types import MappingProxyType
from uuid import UUID


AUTHORITY_TYPE = "C2_SINGLE_CALL_V1"
CREDENTIAL_AUTHORITY_TYPE = "C2_CREDENTIAL_READ_V1"
CONTEXT_FIELDS = frozenset({
    "requestId", "taskId", "portfolioRunId", "provider", "model", "endpoint",
    "inputHash", "promptHash", "datasetHash", "reportHash", "evidenceProjectionHash",
    "wireBodyHash", "promptVersion", "outputSchemaVersion", "credentialProfileId",
})
FIXED_AUTH_FIELDS = MappingProxyType({
    "type": AUTHORITY_TYPE,
    "targetModelVersion": "DeepSeek-V4.1-Flash-1017",
    "maxRequestCount": 1,
    "maxInputTokens": 8192,
    "maxOutputTokens": 3072,
    "maxCostCny": "0.10",
    "credentialAuthorityType": CREDENTIAL_AUTHORITY_TYPE,
    "credentialReadCount": 1,
})
_FIXED_CONTEXT = {
    "provider": "DeepSeek",
    "model": "deepseek-flash",
    "endpoint": "https://api.deepseek.com/chat/completions",
    "promptVersion": "marketing-strategy-prompt.v1",
    "outputSchemaVersion": "marketing-strategy-output.v1",
}
_AUTH_FIELDS = CONTEXT_FIELDS | FIXED_AUTH_FIELDS.keys() | {
    "authorizationId", "nonce", "expiry"
}
_HEX_FIELDS = {
    "requestId", "inputHash", "promptHash", "datasetHash", "reportHash",
    "evidenceProjectionHash", "wireBodyHash",
}
_SCOPE = b"llmall:C2_SINGLE_CALL_V1:APPROVAL\x00"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_SIGNATURE = re.compile(r"[a-f0-9]{128}")
_SYNTHETIC = re.compile(r"c3-synthetic-[A-Za-z0-9]{8,64}")
_MAX_WIRE = 65536


class C2AuthorityError(ValueError):
    """Fail-closed, fixed audit reasons without credential or receipt data."""


def approval_message(issuer, authorization):
    value = {"authorization": authorization, "issuer": issuer}
    return _SCOPE + json.dumps(value, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True, allow_nan=False).encode("ascii")


def _valid(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _uuid(value):
    if type(value) is not str:
        return False
    try:
        parsed = UUID(value)
        return parsed.int != 0 and str(parsed) == value
    except ValueError:
        return False


def _expected(values, fixed):
    return all(type(values.get(key)) is type(value) and values[key] == value
               for key, value in fixed.items())


@functools.lru_cache(maxsize=1)
def _signature_backend():
    """Use the same OpenSSL Ed25519 primitive on the supported worker platforms."""
    try:
        if sys.platform == "win32":
            library = Path(sys.base_prefix, "DLLs", "libcrypto-3.dll").resolve(strict=True)
        elif sys.platform == "linux" and platform.machine() == "x86_64":
            library = Path("/usr/lib/x86_64-linux-gnu/libcrypto.so.3").resolve(strict=True)
            metadata = library.stat()
            if metadata.st_uid != 0 or metadata.st_mode & 0o022:
                raise C2AuthorityError("C2_SIGNATURE_BACKEND_UNAVAILABLE")
        else:
            raise C2AuthorityError("C2_SIGNATURE_BACKEND_UNAVAILABLE")
        crypto = ctypes.CDLL(str(library))
        pointer, bytes_arg, count = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        for name, arguments, result in (
            ("EVP_PKEY_new_raw_public_key_ex", (pointer, bytes_arg, bytes_arg, bytes_arg, count), pointer),
            ("EVP_PKEY_free", (pointer,), None),
            ("EVP_MD_CTX_new", (), pointer),
            ("EVP_MD_CTX_free", (pointer,), None),
            ("EVP_DigestVerifyInit", (pointer, pointer, pointer, pointer, pointer), ctypes.c_int),
            ("EVP_DigestVerify", (pointer, bytes_arg, count, bytes_arg, count), ctypes.c_int),
        ):
            symbol = getattr(crypto, name)
            symbol.argtypes = arguments
            symbol.restype = result
        return crypto
    except (OSError, AttributeError):
        raise C2AuthorityError("C2_SIGNATURE_BACKEND_UNAVAILABLE") from None


def _verify_signature(public_key, message, signature):
    crypto = _signature_backend()
    key = crypto.EVP_PKEY_new_raw_public_key_ex(None, b"ED25519", None, public_key, len(public_key))
    context = crypto.EVP_MD_CTX_new()
    try:
        if not key or not context or crypto.EVP_DigestVerifyInit(context, None, None, None, key) != 1:
            raise C2AuthorityError("C2_SIGNATURE_BACKEND_UNAVAILABLE")
        return crypto.EVP_DigestVerify(context, signature, len(signature), message, len(message)) == 1
    finally:
        if context:
            crypto.EVP_MD_CTX_free(context)
        if key:
            crypto.EVP_PKEY_free(key)


class C2AuthorityVerifier:
    """The caller must obtain the issuer and raw 32-byte public key outside the receipt."""

    def __init__(self, issuer: str, public_key: bytes):
        if not _valid(issuer, _NAME) or type(public_key) is not bytes or len(public_key) != 32:
            raise C2AuthorityError("C2_TRUST_CONFIG_INVALID")
        self._issuer = issuer
        self._public_key = public_key

    def verify(self, receipt, context, wire, *, now):
        if (type(receipt) is not dict or set(receipt) != {"issuer", "authorization", "signature"}
                or type(context) is not dict or set(context) != CONTEXT_FIELDS):
            raise C2AuthorityError("C2_RECEIPT_SHAPE_INVALID")
        if receipt["issuer"] != self._issuer:
            raise C2AuthorityError("C2_ISSUER_UNTRUSTED")
        signed = receipt["authorization"]
        signature = receipt["signature"]
        if type(signed) is not dict or not _valid(signature, _SIGNATURE):
            raise C2AuthorityError("C2_SIGNATURE_INVALID")
        auth = signed.copy()
        if (set(auth) != _AUTH_FIELDS or not _expected(auth, FIXED_AUTH_FIELDS)
                or not _expected(auth, _FIXED_CONTEXT)
                or not all(_valid(auth[k], _DIGEST) for k in _HEX_FIELDS)
                or not all(_uuid(auth[k]) for k in ("authorizationId", "nonce", "taskId", "portfolioRunId"))
                or not _valid(auth["credentialProfileId"], _NAME)
                or type(auth["expiry"]) is not int):
            raise C2AuthorityError("C2_AUTHORIZATION_CONTRACT")
        if not _verify_signature(self._public_key, approval_message(self._issuer, auth), bytes.fromhex(signature)):
            raise C2AuthorityError("C2_SIGNATURE_INVALID")
        if type(now) is not int or now < 0 or now >= auth["expiry"]:
            raise C2AuthorityError("C2_AUTHORIZATION_EXPIRED")
        if (not _expected(context, {key: auth[key] for key in CONTEXT_FIELDS})
                or type(wire) is not bytes or not wire or len(wire) > _MAX_WIRE
                or sha256(wire).hexdigest() != auth["wireBodyHash"]):
            raise C2AuthorityError("C2_REQUEST_BINDING_MISMATCH")
        return auth


class SyntheticCredentialSource:
    """In-memory test fixture only. No dotenv or inherited environment reader exists here."""

    __slots__ = ("_profile_id", "_value")

    def __init__(self, profile_id: str, credential_value: str):
        if not _valid(profile_id, _NAME) or not _valid(credential_value, _SYNTHETIC):
            raise C2AuthorityError("C2_SYNTHETIC_CREDENTIAL_REQUIRED")
        self._profile_id = profile_id
        self._value = credential_value


class OfflineCredentialReader:
    """Reverify the signed C2 grant and use the trusted ledger's one-use compare-and-swap."""

    def __init__(self, verifier, source, claim):
        if (type(verifier) is not C2AuthorityVerifier or type(source) is not SyntheticCredentialSource
                or not callable(claim)):
            raise C2AuthorityError("C2_CREDENTIAL_SOURCE_UNTRUSTED")
        self._verifier = verifier
        self._source = source
        self._claim = claim

    def read(self, receipt, context, wire, *, now):
        claim_credential_read(receipt, context, wire, now=now, verifier=self._verifier,
                              profile_id=self._source._profile_id, claim=self._claim)
        return self._source._value


def claim_credential_read(receipt, context, wire, *, now, verifier, profile_id, claim):
    """Recheck the full signed C2 context immediately before the one-use CAS."""
    grant = verifier.verify(receipt, context, wire, now=now)
    if grant["credentialProfileId"] != profile_id:
        raise C2AuthorityError("C2_CREDENTIAL_PROFILE_MISMATCH")
    if claim(grant, now) is not True:
        raise C2AuthorityError("C2_CREDENTIAL_READ_DENIED")
    return grant
