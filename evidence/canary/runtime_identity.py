"""Verify the exact protected Windows runtime image against a deployment pin."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from types import MappingProxyType

import windows_boundary as boundary


BASELINE = "0efc67434dbeaff599f94424ba05440dd11840db"
RUNNER = "app/evidence/canary/run_live_canary.py"
SOURCES = frozenset({
    RUNNER,
    "app/evidence/canary/windows_boundary.py",
    "app/evidence/canary/replay_boundary.py",
    "app/evidence/canary/runtime_identity.py",
    "app/evidence/canary/user_key_store.py",
    "app/evidence/canary/REQUEST-01-PLAN.json",
    "app/evidence/canary/REQUEST-02-FINDINGS.json",
    "app/evidence/canary/SYNTHETIC-STORES.json",
    "app/decisions/LIVE-REQUEST-HASHES.json",
    "app/llmall-ai-agent/merchant_slice/__init__.py",
    "app/llmall-ai-agent/merchant_slice/model_provider.py",
    "app/llmall-ai-agent/merchant_slice/reasoning.py",
    "app/llmall-ai-agent/merchant_slice/worker.py",
    "app/llmall-ai-agent/merchant_slice/question_scope.py",
    "app/llmall-ai-agent/merchant_slice/requirements.txt",
})
PYTHON_PATH_FILE = b"Lib\nDLLs\ndeps\n"
PY314_SOURCE = "CPYTHON_ORG_3.14.10_WIN_AMD64_EMBEDDED"
PY314_ARCHIVE = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
PY314_INVENTORY = "b48ea1d734967a29d50a32a9fe65410466faac0617721a7687f225203b2923d4"
PY314_DEPS = frozenset({
    "deps/httpx/__init__.py", "deps/langgraph/graph/__init__.py",
    "deps/langsmith/__init__.py", "deps/pydantic/__init__.py",
})
REQUIRED = SOURCES | {
    "python/python.exe", "python/python312.dll", "python/python3.dll",
    "python/vcruntime140.dll", "python/vcruntime140_1.dll", "python/python312._pth",
    "python/Lib/os.py", "python/Lib/encodings/__init__.py",
    "python/DLLs/_ctypes.pyd", "python/DLLs/_hashlib.pyd",
    "python/deps/httpx/__init__.py", "python/deps/langgraph/graph/__init__.py",
    "python/deps/langsmith/__init__.py", "python/deps/pydantic/__init__.py",
}
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_RELATIVE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
MAX_FILE = 64 * 1024 * 1024


class IdentityError(ValueError):
    """Fixed identity refusal suitable for an audit result."""


@dataclass(frozen=True)
class Identity:
    head: str
    manifest_sha256: str
    application_root: Path
    file_sha256: MappingProxyType


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def strict_record(raw, error):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj
    try:
        data = json.loads(raw, object_pairs_hook=unique)
        if type(data) is not dict or canonical(data) != raw:
            raise ValueError("invalid object")
    except (ValueError, TypeError, RecursionError):
        raise IdentityError(error) from None
    return data


def _read_contract():
    raw = boundary.read_runtime_manifest()
    pin = strict_record(boundary.read_runtime_pin(), "CANDIDATE_PIN_INVALID")
    if (set(pin) != {"candidateHead", "manifestSha256"} or type(pin["candidateHead"]) is not str
            or not _HEX40.fullmatch(pin["candidateHead"]) or pin["candidateHead"] == BASELINE
            or type(pin["manifestSha256"]) is not str or not _HEX64.fullmatch(pin["manifestSha256"])):
        raise IdentityError("CANDIDATE_PIN_INVALID")
    digest = sha256(raw).hexdigest()
    if digest != pin["manifestSha256"]:
        raise IdentityError("CANDIDATE_MANIFEST_HASH_MISMATCH")
    manifest = strict_record(raw, "CANDIDATE_MANIFEST_INVALID")
    if manifest.get("candidateHead") != pin["candidateHead"]:
        raise IdentityError("CANDIDATE_HEAD_MISMATCH")
    files = manifest.get("files")
    version = manifest.get("version")
    expected_keys = {"version", "baselineHead", "candidateHead", "files"}
    if version == 2:
        expected_keys.update(("runtimeArchiveSha256", "runtimeSource"))
    if (type(version) is not int or version not in (1, 2) or set(manifest) != expected_keys
            or manifest["baselineHead"] != BASELINE or type(files) is not dict
            or {name for name in files if name.startswith("app/")} != SOURCES):
        raise IdentityError("CANDIDATE_MANIFEST_INVALID")
    if len({name.casefold() for name in files}) != len(files):
        raise IdentityError("CANDIDATE_MANIFEST_INVALID")
    roots = ("app/", "python/", "deps/") if version == 2 else ("app/", "python/")
    for name, record in files.items():
        if (not _RELATIVE.fullmatch(name) or not name.startswith(roots)
                or any(part in {".", "..", "__pycache__"} or part.endswith(".") for part in name.split("/"))
                or name.endswith(".pyc") or type(record) is not dict or set(record) != {"bytes", "sha256"}
                or type(record["bytes"]) is not int or not 0 <= record["bytes"] <= MAX_FILE
                or type(record["sha256"]) is not str or not _HEX64.fullmatch(record["sha256"])):
            raise IdentityError("CANDIDATE_MANIFEST_INVALID")
    if version == 2:
        if manifest["runtimeSource"] != PY314_SOURCE or manifest["runtimeArchiveSha256"] != PY314_ARCHIVE:
            raise IdentityError("CANDIDATE_RUNTIME_SOURCE_INVALID")
        owned = (f'{name}\0{record["bytes"]}\0{record["sha256"]}\n'
                 for name, record in sorted(files.items()) if name.startswith("python/"))
        if sha256("".join(owned).encode()).hexdigest() != PY314_INVENTORY or not PY314_DEPS <= files.keys():
            raise IdentityError("CANDIDATE_PY314_INVENTORY_MISMATCH")
    else:
        if not REQUIRED <= files.keys() or any(p.lower().startswith("python/python314.") for p in files):
            raise IdentityError("CANDIDATE_MANIFEST_INVALID")
        if files["python/python312._pth"] != {
            "bytes": len(PYTHON_PATH_FILE), "sha256": sha256(PYTHON_PATH_FILE).hexdigest()
        }:
            raise IdentityError("CANDIDATE_IMPORT_CONFIG_INVALID")
    return pin["candidateHead"], digest, files, version


def _require_execution_context(root, runner_path, version=1):
    python = root / "python"
    if version == 2:
        if sys.version_info[:3] != (3, 14, 10) or sys.platform != "win32" or sys.maxsize != (1 << 63) - 1:
            raise IdentityError("CANDIDATE_INTERPRETER_VERSION_MISMATCH")
        expected = [python / "python314.zip", python, root / "deps"]
    else:
        expected = [python / part for part in ("Lib", "DLLs", "deps")]
    if (Path(runner_path) != root / RUNNER or Path(__file__) != root / "app/evidence/canary/runtime_identity.py"
            or Path(boundary.__file__) != root / "app/evidence/canary/windows_boundary.py"
            or Path(sys.executable) != python / "python.exe" or not sys.flags.isolated
            or not sys.flags.no_site or not sys.dont_write_bytecode
            or list(map(Path, sys.path)) != expected):
        raise IdentityError("CANDIDATE_EXECUTION_CONTEXT_UNTRUSTED")


@contextmanager
def verified_runtime(runner_path):
    """Keep verified directories held during preflight. No callable supplies the head or root."""
    try:
        root = boundary.windows_trust_root() / "runtime"
        head, digest, files, version = _read_contract()
        if version == 2:
            _require_execution_context(root, runner_path, version)
        else:
            _require_execution_context(root, runner_path)
        with boundary.verified_runtime_tree(files):
            yield Identity(head, digest, root / "app", MappingProxyType({
                path: item["sha256"] for path, item in files.items()
            }))
    except boundary.BoundaryError as error:
        raise IdentityError(str(error)) from None
    except OSError:
        raise IdentityError("CANDIDATE_RUNTIME_UNAVAILABLE") from None
