"""Offline C2 single-call state and budget, built on the sealed SQLite ledger.

No transport, approved key material or production credential source is accepted here.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import threading

if __package__:
    from .marketing_replay_provider import _sealed_runtime, canonical
    from .c2_authority import C2AuthorityVerifier
else:
    from marketing_replay_provider import _sealed_runtime, canonical
    from c2_authority import C2AuthorityVerifier


MAX_INPUT = 8192
MAX_OUTPUT = 3072
HARD_CNY_MICRO = 100_000


class C2LedgerError(ValueError):
    """Fixed error codes only, safe for test and review evidence."""


@dataclass(frozen=True)
class _OfflineCnyPrice:
    provider: str = "DeepSeek"
    model: str = "deepseek-flash"
    currency: str = "MICRO_CNY"
    pricingVersion: str = "c2-peak-cn-2026-11-28.v1"
    inputMicroCny: int = 2
    outputMicroCny: int = 8

    def validate(self):
        if self != _OfflineCnyPrice():
            raise C2LedgerError("C2_PRICE_PIN_MISMATCH")

    def cost(self, input_tokens, output_tokens):
        return self.inputMicroCny * input_tokens + self.outputMicroCny * output_tokens


RESERVED_CNY_MICRO = _OfflineCnyPrice().cost(MAX_INPUT, MAX_OUTPUT)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS c2_consumption (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    request_id TEXT NOT NULL UNIQUE REFERENCES net_calls(request_id),
    binding TEXT NOT NULL,
    credential_reads INTEGER NOT NULL DEFAULT 0 CHECK(credential_reads IN (0,1))
);
CREATE TABLE IF NOT EXISTS c2_response_identity (
    request_id TEXT PRIMARY KEY REFERENCES c2_consumption(request_id),
    supplier_id TEXT NOT NULL,
    supplier_id_hash TEXT NOT NULL UNIQUE,
    identity_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS c2_consume_insert AFTER INSERT ON net_calls BEGIN
    SELECT CASE WHEN c2_verified_binding() IS NULL OR
        json_extract(c2_verified_binding(), '$.requestId') IS NOT NEW.request_id
        THEN RAISE(ABORT, 'C2_VERIFIED_RESERVATION_REQUIRED') END;
    INSERT INTO c2_consumption(slot,request_id,binding) VALUES(1,NEW.request_id,c2_verified_binding());
END;
CREATE TRIGGER IF NOT EXISTS c2_consume_no_delete BEFORE DELETE ON c2_consumption
BEGIN SELECT RAISE(ABORT, 'C2_CONSUMPTION_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS c2_consume_immutable BEFORE UPDATE ON c2_consumption
WHEN NEW.slot IS NOT OLD.slot OR NEW.request_id IS NOT OLD.request_id OR NEW.binding IS NOT OLD.binding
OR OLD.credential_reads IS NOT 0 OR NEW.credential_reads IS NOT 1
BEGIN SELECT RAISE(ABORT, 'C2_CONSUMPTION_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS c2_require_credential BEFORE UPDATE OF state ON net_calls
WHEN NEW.state='REQUEST_SENT' AND NOT EXISTS (
    SELECT 1 FROM c2_consumption WHERE request_id=NEW.request_id AND credential_reads=1
)
BEGIN SELECT RAISE(ABORT, 'C2_CREDENTIAL_PERMIT_REQUIRED'); END;
CREATE TRIGGER IF NOT EXISTS c2_store_identity AFTER UPDATE OF state ON net_calls
WHEN NEW.state='RESPONSE_RECEIVED'
BEGIN
    SELECT CASE WHEN c2_identity() IS NULL THEN RAISE(ABORT, 'C2_RESPONSE_IDENTITY_REQUIRED') END;
    INSERT INTO c2_response_identity VALUES(
        NEW.request_id, c2_supplier_id(),
        json_extract(c2_identity(),'$.supplierCompletionIdSha256'),c2_identity());
END;
CREATE TRIGGER IF NOT EXISTS c2_response_immutable_update BEFORE UPDATE ON c2_response_identity
BEGIN SELECT RAISE(ABORT, 'C2_RESPONSE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS c2_response_immutable_delete BEFORE DELETE ON c2_response_identity
BEGIN SELECT RAISE(ABORT, 'C2_RESPONSE_IMMUTABLE'); END;
"""


def _token_amount(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def check_cny_micro(value):
    if not _token_amount(value, HARD_CNY_MICRO):
        raise C2LedgerError("C2_BUDGET_EXCEEDED")
    return value


def _text(value):
    return canonical(value).decode("utf-8")


class C2SingleCallLedger:
    """One sealed offline pilot per new database; recovery never grants another attempt."""

    def __init__(self, path, archive, verifier):
        if type(verifier) is not C2AuthorityVerifier:
            raise C2LedgerError("C2_VERIFIER_REQUIRED")
        target = Path(path)
        if target.suffix != ".sqlite" or target.is_symlink() or not target.parent.is_dir():
            raise C2LedgerError("C2_ISOLATED_LEDGER_PATH_REQUIRED")
        self.path = target.resolve()
        self.archive = archive
        self.verifier = verifier
        self._active = None
        self._guard = None
        self._mutex = threading.RLock()

    def _take_guard(self):
        if self._guard is not None:
            raise C2LedgerError("C2_PILOT_ACTIVE")
        path = self.path.with_suffix(".lock")
        if path.is_symlink():
            raise C2LedgerError("C2_ISOLATED_LEDGER_PATH_REQUIRED")
        guard = path.open("a+b")
        try:
            if guard.tell() == 0:
                guard.write(b"\0")
                guard.flush()
            guard.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            guard.close()
            raise C2LedgerError("C2_PILOT_ACTIVE") from None
        self._guard = guard

    def close(self):
        """After the supervised process stops, allow fail-closed recovery."""
        with self._mutex:
            if self._guard is not None:
                self._guard.close()
                self._guard = None
            self._active = None

    @contextmanager
    def _ledger(self, *, reservation=None, identity=None, supplier_id=None):
        self._check_path()
        with _sealed_runtime(self.archive) as modules:
            net = modules["network_ledger"]

            class GuardedLedger(net.ModelCallLedger):
                def db(self):
                    conn = super().db()
                    conn.execute("PRAGMA foreign_keys=ON")
                    conn.create_function("c2_verified_binding", 0, lambda: reservation)
                    conn.create_function("c2_identity", 0, lambda: identity)
                    conn.create_function("c2_supplier_id", 0, lambda: supplier_id)
                    return conn

            limits = net.NetworkLimits(max_input_tokens=MAX_INPUT, max_output_tokens=MAX_OUTPUT,
                                       max_task_requests=1, max_task_tokens=MAX_INPUT + MAX_OUTPUT,
                                       max_task_cost_micro=HARD_CNY_MICRO, max_window_cost_micro=HARD_CNY_MICRO)
            try:
                ledger = GuardedLedger(self.path, limits, _OfflineCnyPrice())
                with closing(ledger.db()) as db, db:
                    db.executescript(_SCHEMA)
                yield ledger, modules["response_contract"]
            except net.Denied as error:
                raise C2LedgerError(str(error)) from None
            except sqlite3.Error:
                raise C2LedgerError("C2_LEDGER_TRANSACTION_FAILED") from None

    def _check_path(self):
        for suffix in ("", "-shm", "-wal", "-journal"):
            if Path(str(self.path) + suffix).is_symlink():
                raise C2LedgerError("C2_ISOLATED_LEDGER_PATH_REQUIRED")
        if self.path.exists() and self.path.stat().st_size:
            try:
                with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            except sqlite3.Error:
                raise C2LedgerError("C2_LEDGER_TRANSACTION_FAILED") from None
            if tables and "c2_consumption" not in tables:
                # Do not import legacy AB or C1 history into the C2 admission namespace.
                raise C2LedgerError("C2_FOREIGN_LEDGER")

    def begin(self, receipt, context, wire, *, now):
        binding = self.verifier.verify(receipt, context, wire, now=now)
        check_cny_micro(_OfflineCnyPrice().cost(MAX_INPUT, MAX_OUTPUT))
        with self._mutex:
            self._take_guard()
            try:
                with self._ledger(reservation=_text(binding)) as (ledger, _):
                    if ledger.rows():
                        raise C2LedgerError("C2_PILOT_ALREADY_CONSUMED")
                    req = {
                        "request_id": binding["requestId"],
                        "input_digest": binding["inputHash"],
                        "prompt_version": binding["promptVersion"],
                        "schema_version": binding["outputSchemaVersion"],
                    }
                    entry = ledger.reserve(req, binding["portfolioRunId"], MAX_INPUT, MAX_OUTPUT, wire=wire)
                    if entry["reservedCost"] != RESERVED_CNY_MICRO:
                        raise C2LedgerError("C2_RESERVATION_MISMATCH")
                self._active = _text(binding)
                return dict(binding)
            except BaseException:
                self.close()
                raise

    def _require_active(self, binding, now=None):
        if self._guard is None or _text(binding) != self._active:
            raise C2LedgerError("C2_ACTIVE_BINDING_MISMATCH")
        if now is not None and (type(now) is not int or now >= binding["expiry"]):
            raise C2LedgerError("C2_AUTHORIZATION_EXPIRED")
        return binding["requestId"]

    def claim_credential(self, binding, now):
        with self._mutex:
            rid = self._require_active(binding, now)
            with self._ledger() as (ledger, _), closing(ledger.db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                changed = db.execute(
                    """UPDATE c2_consumption SET credential_reads=1
                    WHERE request_id=? AND binding=? AND credential_reads=0
                      AND EXISTS (SELECT 1 FROM net_calls WHERE request_id=? AND state='BUDGET_RESERVED')""",
                    (rid, self._active, rid),
                ).rowcount
                if changed != 1:
                    raise C2LedgerError("C2_CREDENTIAL_ALREADY_CLAIMED_OR_FORBIDDEN")
            return True

    def mark_sent(self, binding, *, now):
        """Commit the only send marker before the mock transport invocation."""
        with self._mutex:
            rid = self._require_active(binding, now)
            with self._ledger() as (ledger, _):
                ledger.change(rid, "REQUEST_SENT")

    def receive(self, binding, identity, response_bytes):
        if __package__:
            from .c2_response_identity import SupplierResponse
        else:
            from c2_response_identity import SupplierResponse
        with self._mutex:
            rid = self._require_active(binding)
            if (type(identity) is not SupplierResponse or type(response_bytes) is not bytes
                    or identity.request_id != rid or identity.authorization_id != binding["authorizationId"]
                    or identity.wire_body_hash != binding["wireBodyHash"]
                    or identity.response_body_hash != sha256(response_bytes).hexdigest()
                    or identity.provider != binding["provider"] or identity.source != "MOCK_TRANSPORT"):
                raise C2LedgerError("C2_RESPONSE_BINDING_MISMATCH")
            if not (_token_amount(identity.input_tokens, MAX_INPUT) and _token_amount(identity.output_tokens, MAX_OUTPUT)):
                raise C2LedgerError("C2_RESPONSE_TOKEN_LIMIT")
            identity.assert_matches_response_bytes(response_bytes)
            encoded = _text(identity.public_record())
            with self._ledger(identity=encoded, supplier_id=identity.completion_id) as (ledger, _):
                ledger.change(rid, "RESPONSE_RECEIVED")

    def settle(self, binding):
        with self._mutex:
            rid = self._require_active(binding)
            try:
                with self._ledger() as (ledger, _), closing(ledger.db()) as db:
                    record = db.execute("SELECT identity_json FROM c2_response_identity WHERE request_id=?", (rid,)).fetchone()
                    if record is None:
                        raise C2LedgerError("C2_RESPONSE_IDENTITY_REQUIRED")
                    identity = json.loads(record[0])
                    prompt = identity["usage"]["prompt_tokens"]
                    completion = identity["usage"]["completion_tokens"]
                    if not (_token_amount(prompt, MAX_INPUT) and _token_amount(completion, MAX_OUTPUT)
                            and _OfflineCnyPrice().cost(prompt, completion) <= RESERVED_CNY_MICRO):
                        raise C2LedgerError("C2_SETTLEMENT_LIMIT")
                    check_cny_micro(_OfflineCnyPrice().cost(prompt, completion))
                    ledger.reconcile(rid, {"input_tokens": prompt, "output_tokens": completion},
                                     {"finishReason": identity["finishReason"]})
            finally:
                self.close()
            return self.snapshot()

    def recover(self):
        """Reconcile safe local state only after the process-held guard is released."""
        with self._mutex:
            self._take_guard()
            try:
                with self._ledger() as (ledger, response):
                    rows = ledger.rows()
                    if rows:
                        row, = rows
                        rid = row["request_id"]
                        if row["state"] == "REQUEST_SENT":
                            ledger.change(rid, "REQUEST_OUTCOME_UNKNOWN", usage="USAGE_UNKNOWN")
                        elif row["state"] == "BUDGET_RESERVED":
                            ledger.reject_response(response.SafeDiagnostic(
                                response.Code.NOT_SENT, None, None, None, rid,
                                response.State.BUDGET_RELEASED, response.UsageState.CONFIRMED_NOT_SENT))
                        elif row["state"] == "REQUEST_FAILED":
                            ledger.change(rid, "BUDGET_RELEASED", usage="CONFIRMED_NOT_SENT", release=True, actual_tokens=0)
                return self.snapshot()
            finally:
                self.close()

    def snapshot(self):
        # Observers get validated identity metadata and ID digest only.
        with self._ledger() as (ledger, _), closing(ledger.db()) as db:
            rows = ledger.rows()
            if not rows:
                return {"status": "NO_RESERVATION", "realModelRequests": 0}
            row, = rows
            rid = row["request_id"]
            bound = db.execute("SELECT credential_reads FROM c2_consumption WHERE request_id=?", (rid,)).fetchone()
            public = db.execute("SELECT identity_json FROM c2_response_identity WHERE request_id=?", (rid,)).fetchone()
            if bound is None:
                raise C2LedgerError("C2_RESERVATION_BINDING_MISSING")
            states = {
                "REQUEST_OUTCOME_UNKNOWN": "UNKNOWN_DELIVERY",
                "USAGE_UNKNOWN": "RESPONSE_RECEIVED",
                "USAGE_RECONCILED": "RESPONSE_RECEIVED",
            }
            status = states.get(row["state"], row["state"])
            if row["state"] == "BUDGET_RELEASED":
                status = "CONFIRMED_NOT_SENT" if row["usage_status"] == "CONFIRMED_NOT_SENT" else "SETTLED"
            events = [e["state"] for e in db.execute("SELECT state FROM net_events ORDER BY id")]
            return {
                "requestId": rid, "status": status, "sealedLedgerState": row["state"],
                "usageStatus": row["usage_status"], "heldMicroCny": row["held_cost"],
                "reservedMicroCny": row["max_cost"], "credentialReads": bound[0],
                "identity": json.loads(public[0]) if public else None,
                "sendMarkers": events.count("REQUEST_SENT"), "realModelRequests": 0, "ledgerEvents": events,
            }
