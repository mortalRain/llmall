"""C2 Linux providers for protected MOCK material. Production admission stays closed."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import os
from pathlib import Path
import stat
import sys
from typing import Protocol
from zipfile import ZipFile

from .c2_authority import (
    C2AuthorityError, C2AuthorityVerifier, SyntheticCredentialSource, claim_credential_read,
)
from .marketing_replay_provider import ARCHIVE_HASH
from .model_provider import ModelFailure, parse_object

UID = 65532
GID = 65532
LINUX_WHEEL = "tokenizers-0.22.2-cp39-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
LINUX_WHEEL_SHA256 = "369cc9fc8cc10cb24143873a0d95438bb8ee257bb80c71989e3ee290e8d72c67"


class TrustAnchorProvider(Protocol):
    def load(self, *, now: int) -> C2AuthorityVerifier: ...


class CredentialProvider(Protocol):
    def read(self, receipt, context, wire, *, now: int) -> str: ...


def _worker_identity():
    if sys.platform != "linux" or (os.geteuid(), os.getegid()) != (UID, GID):
        raise C2AuthorityError("C2_LINUX_EXECUTION_SUBJECT_REJECTED")


def _protected_read(path, *, owner, mode, limit, rejection):
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        metadata = os.fstat(fd)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != owner
                or stat.S_IMODE(metadata.st_mode) != mode or not 0 < metadata.st_size <= limit
                or not os.fstatvfs(fd).f_flag & os.ST_RDONLY):
            raise C2AuthorityError(rejection)
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(limit + 1)
        if not 0 < len(raw) <= limit:
            raise C2AuthorityError(rejection)
        return raw
    except OSError:
        raise C2AuthorityError(rejection) from None
    finally:
        if fd is not None:
            os.close(fd)


def _public_document(path, rejection):
    raw = _protected_read(path, owner=0, mode=0o444, limit=4096, rejection=rejection)
    try:
        return parse_object(raw)
    except ModelFailure:
        raise C2AuthorityError(rejection) from None


@dataclass(frozen=True, slots=True)
class FileTrustAnchorProvider:
    policy: Path
    key: Path

    def load(self, *, now):
        _worker_identity()
        error = "C2_TRUST_ANCHOR_NOT_ESTABLISHED"
        policy = _public_document(self.policy, error)
        if (type(policy) is not dict or set(policy) != {"class", "algorithm", "issuer", "sha256",
                "notBefore", "notAfter", "revoked"}
                or policy["class"] != "SYNTHETIC_TEST" or policy["algorithm"] != "Ed25519"
                or policy["revoked"] is not False or type(now) is not int
                or type(policy["notBefore"]) is not int or type(policy["notAfter"]) is not int
                or not policy["notBefore"] <= now < policy["notAfter"]):
            raise C2AuthorityError(error)
        key = _protected_read(self.key, owner=0, mode=0o444, limit=32, rejection=error)
        if len(key) != 32 or sha256(key).hexdigest() != policy["sha256"]:
            raise C2AuthorityError(error)
        return C2AuthorityVerifier(policy["issuer"], key)


class FileCredentialProvider:
    """Read a protected, synthetic C2 file only after the original credential CAS."""

    def __init__(self, verifier, profile, credential, claim):
        _worker_identity()
        if type(verifier) is not C2AuthorityVerifier:
            raise C2AuthorityError("C2_CREDENTIAL_SOURCE_NOT_VERIFIED")
        self._verifier = verifier
        self._claim = claim
        self._profile = Path(profile)
        self._credential = Path(credential)

    def read(self, receipt, context, wire, *, now):
        _worker_identity()
        error = "C2_CREDENTIAL_SOURCE_NOT_VERIFIED"
        spec = _public_document(self._profile, error)
        if (type(spec) is not dict or set(spec) != {"class", "profileId", "provider", "model", "endpoint",
                "uid", "gid", "notAfter"}
                or (spec["class"], spec["provider"], spec["model"], spec["endpoint"]) != (
                    "SYNTHETIC_TEST", "DeepSeek", "deepseek-flash", "https://api.deepseek.com/chat/completions")
                or (spec["uid"], spec["gid"]) != (UID, GID)
                or type(spec["notAfter"]) is not int or type(now) is not int or now >= spec["notAfter"]):
            raise C2AuthorityError(error)
        claim_credential_read(receipt, context, wire, now=now, verifier=self._verifier,
                              profile_id=spec["profileId"], claim=self._claim)
        raw = _protected_read(self._credential, owner=UID, mode=0o400, limit=128, rejection=error)
        try:
            return SyntheticCredentialSource(spec["profileId"], raw.decode("ascii"))._value
        except (UnicodeError, C2AuthorityError):
            raise C2AuthorityError(error) from None


@dataclass(frozen=True, slots=True)
class LinuxTokenizer:
    wheel: Path
    runtime: Path

    def estimate(self, wire, archive):
        _worker_identity()
        tokenizer = _load_tokenizer(self.wheel, self.runtime, Path(archive))
        return len(tokenizer.encode(wire.decode("utf-8"), add_special_tokens=False).ids) + 256


def _pinned(path, expected, limit):
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit or sha256(raw).hexdigest() != expected:
        raise C2AuthorityError("C2_LINUX_TOKENIZER_PIN_MISMATCH")
    return raw


@lru_cache(maxsize=2)
def _load_tokenizer(wheel, runtime, archive):
    package = runtime.resolve(strict=True)
    with ZipFile(BytesIO(_pinned(wheel, LINUX_WHEEL_SHA256, 8_000_000))) as source:
        wanted = {name: source.read(name) for name in source.namelist()
                  if name.startswith("tokenizers/") and name.endswith((".py", ".so"))}
    files = {file.relative_to(package).as_posix(): file for file in (package / "tokenizers").rglob("*")
             if file.is_file() and file.suffix in {".py", ".so"}}
    if (not wanted or set(files) != set(wanted)
            or any(file.is_symlink() or not file.resolve().is_relative_to(package)
                   or file.read_bytes() != wanted[name] for name, file in files.items())):
        raise C2AuthorityError("C2_LINUX_TOKENIZER_PIN_MISMATCH")
    with ZipFile(BytesIO(_pinned(archive, ARCHIVE_HASH, 12_000_000))) as source:
        model = source.read("source/vendor/tokenizer.json")
    sys.path.insert(0, str(package))
    try:
        tokenizer = import_module("tokenizers")
        if Path(tokenizer.__file__).resolve() != files["tokenizers/__init__.py"].resolve():
            raise C2AuthorityError("C2_LINUX_TOKENIZER_IMPORT_MISMATCH")
        return tokenizer.Tokenizer.from_str(model.decode("utf-8"))
    finally:
        sys.path.pop(0)
