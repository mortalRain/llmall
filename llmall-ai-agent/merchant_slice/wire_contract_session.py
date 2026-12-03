"""Durable checkpoints for the C6 offline compatibility entry point."""
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
import sqlite3

from .c2_remote_provider import MODE, run_remote_mock
from .c2_single_call_ledger import C2SingleCallLedger
from .wire_contract_registry import (
    C2, WireContractError, authorize, c2_draft, encode, select, verify_wire,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wire_session (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    version TEXT NOT NULL,
    contract_hash TEXT NOT NULL,
    slot INTEGER NOT NULL,
    request_id TEXT NOT NULL,
    state TEXT NOT NULL,
    authority_hash TEXT,
    wire_hash TEXT
);
"""
_EVENTS = """
CREATE TABLE IF NOT EXISTS wire_events (
    event_id INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    request_id TEXT NOT NULL,
    state TEXT NOT NULL
);
"""
_ADVANCE = {
    "SELECTED": "AUTHORIZED",
    "AUTHORIZED": "WIRE_VERIFIED",
    "WIRE_VERIFIED": "BUDGET_RESERVED",
    "BUDGET_RESERVED": "REQUEST_SENT",
}
_RECOVER = {
    "SELECTED": "INTERRUPTED_NOT_SENT",
    "AUTHORIZED": "INTERRUPTED_NOT_SENT",
    "WIRE_VERIFIED": "INTERRUPTED_NOT_SENT",
    "BUDGET_RESERVED": "CONFIRMED_NOT_SENT",
    "REQUEST_SENT": "UNKNOWN_DELIVERY",
}


class WireSession:
    """One version per local database. Peers may observe or recover, never rearm it."""

    def __init__(self, path, sources, version):
        self.contract = select(version)
        path = Path(path)
        if path.suffix != ".sqlite" or not path.parent.is_dir():
            raise WireContractError("WIRE_LEDGER_PATH_REJECTED")
        for suffix in ("", "-journal", "-wal", "-shm"):
            if Path(str(path) + suffix).is_symlink():
                raise WireContractError("WIRE_LEDGER_PATH_REJECTED")
        self.path = path.resolve()
        self.sources = sources

    @contextmanager
    def _transaction(self, *, create=False):
        if not create and not self.path.is_file():
            raise WireContractError("WIRE_SESSION_NOT_FOUND")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            names = {record[0] for record in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if names - {"wire_session", "wire_events"}:
                raise WireContractError("CROSS_CONTRACT_LEDGER_REJECTED")
            if create:
                db.execute(_SCHEMA)
                db.execute(_EVENTS)
            elif "wire_session" not in names:
                raise WireContractError("WIRE_SESSION_NOT_FOUND")
            yield db

    def _read(self, db, request_id=None):
        record = db.execute("SELECT * FROM wire_session WHERE singleton=1").fetchone()
        if record is None:
            raise WireContractError("WIRE_SESSION_NOT_FOUND")
        if (record["version"], record["contract_hash"]) != (self.contract.version, self.contract.digest):
            raise WireContractError("CROSS_CONTRACT_LEDGER_REJECTED")
        if not 0 <= record["slot"] < len(self.contract.requests):
            raise WireContractError("WIRE_SESSION_BINDING_REJECTED")
        request = self.contract.requests[record["slot"]]
        if request[1] != record["request_id"] or record["wire_hash"] not in (None, request[3]):
            raise WireContractError("WIRE_SESSION_BINDING_REJECTED")
        if request_id is not None and record["request_id"] != request_id:
            raise WireContractError("WIRE_REQUEST_SEQUENCE_REJECTED")
        return record

    def _record(self, db, request_id, state):
        db.execute("INSERT INTO wire_events(version,request_id,state) VALUES(?,?,?)",
                   (self.contract.version, request_id, state))

    def start(self, request_id):
        expected = self.contract.requests[0][1]
        if request_id != expected:
            raise WireContractError("WIRE_REQUEST_SEQUENCE_REJECTED")
        with self._transaction(create=True) as db:
            db.execute("""INSERT OR IGNORE INTO wire_session VALUES(1,?,?,0,?,'SELECTED',NULL,NULL)""",
                       (self.contract.version, self.contract.digest, expected))
            self._read(db, request_id)
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise WireContractError("WIRE_AUTHORITY_ALREADY_CONSUMED")

            self._record(db, request_id, "SELECTED")

    def events(self, request_id):
        with self._transaction() as db:
            self._read(db, request_id)
            return [dict(row) for row in db.execute(
                "SELECT version,request_id,state FROM wire_events ORDER BY event_id")]

    def inspect(self, request_id):
        with self._transaction() as db:
            row = self._read(db, request_id)
            return {key: row[key] for key in row.keys() if key != "singleton"}

    def _advance(self, db, row, expected, *, authority=None, wire=None):
        if row["state"] != expected:
            raise WireContractError("WIRE_AUTHORITY_ALREADY_CONSUMED")
        db.execute("""UPDATE wire_session SET state=?, authority_hash=coalesce(?,authority_hash),
                   wire_hash=coalesce(?,wire_hash) WHERE singleton=1""",
                   (_ADVANCE[expected], authority, wire))
        self._record(db, row["request_id"], _ADVANCE[expected])

    def check_authority(self, request_id, scope, payload, pin, *, now, c2_verifier=None):
        digest = authorize(self.contract.version, scope, payload, pin, self.sources, self.path,
                           now=now, c2_verifier=c2_verifier)
        with self._transaction() as db:
            row = self._read(db, request_id)
            if row["authority_hash"] not in (None, digest):
                raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
            self._advance(db, row, "SELECTED", authority=digest)

    def check_wire(self, request_id, body):
        with self._transaction() as db:
            row = self._read(db, request_id)
            slot = self.contract.requests[row["slot"]][0]
            packet = encode(self.contract.version, slot, self.sources)
            verify_wire(packet, body)
            self._advance(db, row, "AUTHORIZED", wire=sha256(body).hexdigest())

    def reserve(self, request_id):
        with self._transaction() as db:
            row = self._read(db, request_id)
            self._advance(db, row, "WIRE_VERIFIED")

    def _mark_sent(self, request_id, expected_authority, body):
        with self._transaction() as db:
            row = self._read(db, request_id)
            if (row["authority_hash"] != expected_authority
                    or row["wire_hash"] != sha256(body).hexdigest()):
                raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
            self._advance(db, row, "BUDGET_RESERVED")

    def _settle(self, request_id, status):
        with self._transaction() as db:
            row = self._read(db, request_id)
            if row["state"] != "REQUEST_SENT":
                raise WireContractError("WIRE_AUTHORITY_ALREADY_CONSUMED")
            self._record(db, request_id, status)
            if status == "SETTLED" and row["slot"] + 1 < len(self.contract.requests):
                next_id = self.contract.requests[row["slot"] + 1][1]
                self._record(db, next_id, "SELECTED")
                db.execute("""UPDATE wire_session SET slot=slot+1, request_id=?, state='SELECTED',
                           wire_hash=NULL WHERE singleton=1""", (next_id,))
            else:
                db.execute("UPDATE wire_session SET state=? WHERE singleton=1", (status,))

    def run_legacy_mock(self, request_id, body, scope, payload, pin, *, now):
        if self.contract.version == C2:
            raise WireContractError("CROSS_CONTRACT_AUTHORITY_REJECTED")
        authority = authorize(self.contract.version, scope, payload, pin, self.sources, self.path, now=now)
        self._mark_sent(request_id, authority, body)
        # A fixed local response. Neither legacy adapter exposes a network outlet here.
        response = {"transport": "MOCK_TRANSPORT", "requestId": request_id, "status": "SETTLED",
                    "contractVersion": self.contract.version}
        self._settle(request_id, "SETTLED")
        return response

    def _check_c2_ledger(self, ledger):
        if self.contract.version != C2 or type(ledger) is not C2SingleCallLedger:
            raise WireContractError("CROSS_CONTRACT_LEDGER_REJECTED")
        expected_ledger_path = self.path.with_name(self.path.stem + "-native.sqlite")
        if ledger.path != expected_ledger_path:
            raise WireContractError("CROSS_CONTRACT_LEDGER_REJECTED")

    def run_c2_mock(self, request_id, body, payload, pin, *, now, ledger, credential_reader,
                    transport, tokenizer_runtime):
        self._check_c2_ledger(ledger)
        authority = authorize(C2, self.contract.authorization_scope, payload, pin, self.sources, self.path,
                              now=now, c2_verifier=ledger.verifier)
        self._mark_sent(request_id, authority, body)
        request = c2_draft(self.sources)["request"]
        result = run_remote_mock(mode=MODE, receipt=payload["receipt"], request=request, wire=body,
                                 credential_profile_id=payload["profile"], ledger=ledger,
                                 credential_reader=credential_reader, transport=transport,
                                 archive=self.sources.wp21, tokenizer_runtime=tokenizer_runtime)
        if result["status"] not in {"SETTLED", "UNKNOWN_DELIVERY", "CONFIRMED_NOT_SENT"}:
            raise WireContractError("WIRE_SESSION_BINDING_REJECTED")
        self._settle(request_id, result["status"])
        return result

    def recover(self, request_id):
        with self._transaction() as db:
            row = self._read(db, request_id)
            state = _RECOVER.get(row["state"], row["state"])
            if state != row["state"]:
                self._record(db, request_id, state)
                db.execute("UPDATE wire_session SET state=? WHERE singleton=1", (state,))
        return self.inspect(request_id)

    def recover_c2(self, request_id, ledger):
        """Reconcile the original C2 ledger after the supervised owner has exited."""
        self._check_c2_ledger(ledger)
        route = self.inspect(request_id)
        native = ledger.recover()
        if native.get("requestId", request_id) != request_id:
            raise WireContractError("WIRE_SESSION_BINDING_REJECTED")
        if route["state"] == "REQUEST_SENT" and native["status"] in ("SETTLED", "CONFIRMED_NOT_SENT"):
            # The native transaction may commit before the outer worker reports it.
            self._settle(request_id, native["status"])
        return {"route": self.recover(request_id), "nativeLedger": native}
