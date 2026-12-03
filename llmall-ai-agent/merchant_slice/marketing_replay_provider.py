"""Credential-free C1 seam for the sealed NEXT21 Replay, response adapter, and ledger."""
from contextlib import closing, contextmanager
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import sqlite3
import sys
from threading import RLock
from time import monotonic_ns
from types import ModuleType
from uuid import UUID
from zipfile import BadZipFile, ZipFile

if __package__:
    from .marketing_model_contract import OUTPUT_VERSION, PROMPT, PROMPT_VERSION
    from .model_provider import ModelFailure, canonical, parse_object
else:
    from marketing_model_contract import OUTPUT_VERSION, PROMPT, PROMPT_VERSION
    from model_provider import ModelFailure, canonical, parse_object


ARCHIVE_HASH = "a1a380ef6a3945af4e11a0acf68ac90f8fe013e0064b6e39a38a4dc4d76d42a2"
FIXTURE_VERSION = "NEXT54-C1-REPLAY-V1"
MODEL = "deepseek-flash"
MAX_ARCHIVE_BYTES = 12_000_000
MAX_FIXTURE_BYTES = 16_000_000
MAX_REQUEST_BYTES = 65_536
MAX_RESPONSE_BYTES = 65_536
_SEALED_NAMES = (
    "llm_input", "llm_contract", "response_contract", "failure_evidence", "llm_provider",
    "llm_evaluator", "llm_dispatch", "network_ledger", "deepseek_adapter",
)
_RUNTIME = RLock()


class ReplayFailure(ValueError):
    """A closed internal error, safe to expose without source or credential details."""


def _fingerprint(data):
    return sha256(data).hexdigest()


def _bounded_read(path, length, message):
    with Path(path).open("rb") as file:
        value = file.read(length + 1)
    if len(value) > length:
        raise ReplayFailure(message)
    return value


def _canonical_id(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def _digest(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def request_binding(request):
    """Canonical request and prompt identity used to seal and look up provider fixtures."""
    publication = request.get("publication") if type(request) is dict else None
    if (type(publication) is not dict or
            not all(_canonical_id(publication.get(k)) for k in ("taskId", "portfolioRunId")) or
            not all(_digest(publication.get(k)) for k in ("datasetHash", "reportHash", "projectionHash"))):
        raise ReplayFailure("REPLAY_PUBLICATION_BINDING")
    request_bytes = canonical(request)
    input_hash = _fingerprint(request_bytes)
    request_id = _fingerprint(canonical({
        "inputHash":input_hash, "promptVersion":PROMPT_VERSION, "mode":"REPLAY",
    }))
    messages = [
        {"role":"system", "content":PROMPT},
        {"role":"user", "content":canonical({
            "requestId":request_id, "inputHash":input_hash, "payload":request,
        }).decode("utf-8")},
    ]
    prompt_bytes = canonical(messages)
    if len(prompt_bytes) > MAX_REQUEST_BYTES:
        raise ReplayFailure("REPLAY_REQUEST_LIMIT")
    return {"requestId":request_id, "inputHash":input_hash,
            "promptVersion":PROMPT_VERSION, "promptHash":_fingerprint(prompt_bytes),
            "messages":messages}


def fixture_envelope(content, *, finish="stop"):
    """Construct a supplier-shaped, synthetic fixture; usage is format-only, never charged."""
    return {
        "object":"chat.completion", "model":MODEL, "system_fingerprint":"c1-synthetic-replay-v1",
        "choices":[{"finish_reason":finish, "message":{
            "role":"assistant", "content":content if type(content) is str else canonical(content).decode("utf-8"),
        }}],
        "usage":{
            "prompt_tokens":0, "completion_tokens":0, "total_tokens":0,
            "prompt_cache_hit_tokens":0, "prompt_cache_miss_tokens":0,
            "completion_tokens_details":{"reasoning_tokens":0},
        },
    }


@lru_cache(maxsize=2)
def _archive_sources(path):
    archive_data = _bounded_read(path, MAX_ARCHIVE_BYTES, "REPLAY_ARCHIVE_LIMIT")
    if _fingerprint(archive_data) != ARCHIVE_HASH:
        raise ReplayFailure("REPLAY_ARCHIVE_HASH")
    try:
        with ZipFile(BytesIO(archive_data)) as archive:
            return {name:archive.read(f"source/host/{name}.py") for name in _SEALED_NAMES}
    except (KeyError, BadZipFile):
        raise ReplayFailure("REPLAY_ARCHIVE_CONTENT") from None


@contextmanager
def _sealed_runtime(archive_path):
    sources = _archive_sources(str(Path(archive_path).resolve(strict=True)))
    # The sealed modules import each other by top-level name. Keep these names isolated
    # from the WP9/WP10 runtime and restore them even when the archived decoder rejects.
    with _RUNTIME:
        prior = {name:sys.modules.get(name) for name in sources}
        old_path = sys.path[:]
        loaded = {}
        try:
            for name, raw in sources.items():
                module = ModuleType(name)
                module.__file__ = str(Path(archive_path)/"source"/"host"/(name+".py"))
                sys.modules[name] = module
                exec(compile(raw, module.__file__, "exec"), module.__dict__)
                loaded[name] = module
            yield loaded
        finally:
            for name, module in prior.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
            sys.path[:] = old_path


def _ledger_path(settings):
    root = Path(settings["scratch"])
    if root.is_symlink() or not root.is_dir():
        raise ReplayFailure("REPLAY_LEDGER_PATH")
    root = root.resolve(strict=True)
    path = Path(settings.get("ledger", root/"model-replay.sqlite"))
    if (path.is_symlink() or any(Path(str(path)+suffix).is_symlink()
                                 for suffix in ("-journal", "-wal", "-shm")) or
            path.resolve().parent != root or path.suffix != ".sqlite"):
        raise ReplayFailure("REPLAY_LEDGER_PATH")
    return path.resolve()


def _fixture(settings, input_hash):
    raw = _bounded_read(settings["fixture"], MAX_FIXTURE_BYTES, "REPLAY_FIXTURE_LIMIT")
    fingerprint = _fingerprint(raw)
    if fingerprint != settings["fixtureSha256"]:
        raise ReplayFailure("REPLAY_FIXTURE_HASH")
    try:
        content = parse_object(raw)
    except ModelFailure:
        raise ReplayFailure("REPLAY_FIXTURE_INVALID") from None
    if (set(content) != {"fixtureVersion", "responses"} or
            content["fixtureVersion"] != FIXTURE_VERSION or
            type(content["responses"]) is not dict or
            not all(_digest(key) for key in content["responses"])):
        raise ReplayFailure("REPLAY_FIXTURE_INVALID")
    if input_hash not in content["responses"]:
        return {}, fingerprint
    item = content["responses"][input_hash]
    return {input_hash:item.encode("utf-8") if type(item) is str else canonical(item)}, fingerprint


def _init_audit(ledger):
    with closing(ledger.db()) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS marketing_replay_calls (
                request_id TEXT PRIMARY KEY REFERENCES net_calls(request_id),
                record_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS marketing_replay_verdicts (
                request_id TEXT PRIMARY KEY REFERENCES marketing_replay_calls(request_id),
                verdict TEXT NOT NULL CHECK(verdict IN ('ACCEPTED', 'REJECTED'))
            );
            CREATE TRIGGER IF NOT EXISTS marketing_replay_calls_no_update
                BEFORE UPDATE ON marketing_replay_calls BEGIN SELECT RAISE(ABORT, 'IMMUTABLE'); END;
            CREATE TRIGGER IF NOT EXISTS marketing_replay_calls_no_delete
                BEFORE DELETE ON marketing_replay_calls BEGIN SELECT RAISE(ABORT, 'IMMUTABLE'); END;
            CREATE TRIGGER IF NOT EXISTS marketing_replay_verdicts_no_update
                BEFORE UPDATE ON marketing_replay_verdicts BEGIN SELECT RAISE(ABORT, 'IMMUTABLE'); END;
            CREATE TRIGGER IF NOT EXISTS marketing_replay_verdicts_no_delete
                BEFORE DELETE ON marketing_replay_verdicts BEGIN SELECT RAISE(ABORT, 'IMMUTABLE'); END;
        """)


def _cached_audit(ledger, request_id):
    with closing(ledger.db()) as db:
        row = db.execute("""
            SELECT replay.record_json, call.state, call.usage_status
            FROM marketing_replay_calls replay
            JOIN net_calls call ON call.request_id = replay.request_id
            WHERE replay.request_id = ?
        """, (request_id,)).fetchone()
    if row is None:
        return None
    if row["state"] != "BUDGET_RELEASED" or row["usage_status"] != "CONFIRMED_NOT_SENT":
        raise ReplayFailure("REPLAY_LEDGER_BINDING")
    return parse_object(row["record_json"])


def _decode(modules, provider, binding):
    try:
        raw = provider.complete({"input_digest":binding["inputHash"]})
    except modules["llm_provider"].ProviderError:
        return None, None, None, "REPLAY_MISS"
    if type(raw) is not bytes or len(raw) > MAX_RESPONSE_BYTES:
        return None, None, None, "RESPONSE_SIZE"
    adapter = modules["deepseek_adapter"].DeepSeekChatCompletionsAdapter(tokenizer=object())
    decoded = adapter.decode(raw)
    finish = decoded.finish.value if decoded.finish else None
    if decoded.rejection.value != "ACCEPTED":
        return None, None, finish, decoded.rejection.value
    try:
        payload = parse_object(decoded.output)
    except ModelFailure:
        return None, None, finish, "MODEL_FORMAT_INVALID"
    if modules["failure_evidence"].inspect_structure(payload, None)["sensitive"]:
        return None, None, finish, "SENSITIVE_RESPONSE_CONTENT"
    return payload, _fingerprint(decoded.output), finish, None


def run(request, settings):
    """Read one sealed fixture with no live transport, then retain only safe ledger metadata."""
    if settings.get("mode", "REPLAY") != "REPLAY":
        raise ReplayFailure("REPLAY_MODE_FORBIDDEN")
    binding = request_binding(request)
    path = _ledger_path(settings)
    records, fixture_hash = _fixture(settings, binding["inputHash"])
    publication = request["publication"]
    try:
        with _sealed_runtime(settings["archive"]) as modules:
            net = modules["network_ledger"]
            ledger = net.ModelCallLedger(path)
            _init_audit(ledger)
            request_id = binding["requestId"]
            cached = _cached_audit(ledger, request_id)
            base_audit = {k:binding[k] for k in ("requestId", "inputHash", "promptHash", "promptVersion")}
            base_audit.update({k:publication[k] for k in ("taskId", "portfolioRunId", "datasetHash")})
            base_audit.update(provider="WP21_REPLAY_PROVIDER", model=MODEL, fixtureVersion=FIXTURE_VERSION,
                              fixtureHash=fixture_hash, archiveHash=ARCHIVE_HASH, replayMode="REPLAY",
                              usageSource="NOT_EXECUTED", actualInputTokens=0, actualOutputTokens=0, actualCost=0)
            if cached is not None:
                if any(cached.get(k) != v for k, v in base_audit.items()):
                    raise ReplayFailure("REPLAY_LEDGER_BINDING")
            else:
                req = {"request_id":request_id, "prompt_version":PROMPT_VERSION,
                       "schema_version":OUTPUT_VERSION, "input_digest":binding["inputHash"]}
                ledger.reserve(req, publication["portfolioRunId"], 0, 0)
            provider = modules["llm_provider"].ReplayProvider(records)
            started = monotonic_ns()
            payload, response_hash, finish, reason = _decode(modules, provider, binding)
            decoded = {"requestStatus":"REPLAY_DECODED" if reason is None else "REPLAY_REJECTED",
                       "reason":reason, "finishReason":finish, "responseHash":response_hash}
            if provider.network_attempts != 0:
                raise ReplayFailure("REPLAY_NETWORK_ATTEMPT")
            if cached is not None:
                if any(cached.get(k) != v for k, v in decoded.items()):
                    raise ReplayFailure("REPLAY_LEDGER_BINDING")
                return {"payload":payload, "audit":cached}
            latency = (monotonic_ns() - started) // 1_000_000
            audit = {**base_audit, **decoded, "latencyMs":latency}
            # The sealed ledger records the factual transport outcome. The extension
            # records the distinct local REPLAY outcome against the same reservation.
            diagnostic = modules["response_contract"]
            ledger.reject_response(diagnostic.SafeDiagnostic(
                diagnostic.Code.NOT_SENT, None, diagnostic.finish_value(finish), None, request_id,
                diagnostic.State.BUDGET_RELEASED, diagnostic.UsageState.CONFIRMED_NOT_SENT,
            ))
            with closing(ledger.db()) as db, db:
                db.execute("INSERT INTO marketing_replay_calls VALUES (?,?)",
                           (request_id, canonical(audit).decode("utf-8")))
            return {"payload":payload, "audit":audit}
    except ReplayFailure:
        raise
    except (OSError, sqlite3.Error, KeyError, ValueError):
        raise ReplayFailure("REPLAY_LEDGER_UNAVAILABLE") from None


def record_verdict(settings, audit, accepted):
    """Bind the caller's separate schema/evidence review without altering transport metadata."""
    if type(accepted) is not bool or (accepted and audit.get("requestStatus") != "REPLAY_DECODED"):
        raise ReplayFailure("REPLAY_VERDICT_BINDING")
    request_id = audit.get("requestId")
    if not _digest(request_id):
        raise ReplayFailure("REPLAY_VERDICT_BINDING")
    path = _ledger_path(settings)
    if not path.is_file():
        raise ReplayFailure("REPLAY_VERDICT_BINDING")
    verdict = "ACCEPTED" if accepted else "REJECTED"
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        stored = db.execute("SELECT record_json FROM marketing_replay_calls WHERE request_id=?",
                            (request_id,)).fetchone()
        if stored is None or parse_object(stored[0]) != audit:
            raise ReplayFailure("REPLAY_VERDICT_BINDING")
        db.execute("INSERT OR IGNORE INTO marketing_replay_verdicts VALUES (?,?)", (request_id, verdict))
        observed = db.execute("SELECT verdict FROM marketing_replay_verdicts WHERE request_id=?",
                              (request_id,)).fetchone()
        if observed != (verdict,):
            raise ReplayFailure("REPLAY_VERDICT_BINDING")
