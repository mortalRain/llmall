"""Compose-owned Linux entry point reusing C6/C4/C3 for a single offline request."""
from dataclasses import dataclass
from pathlib import Path
import time

from .c2_linux_runtime import FileCredentialProvider, FileTrustAnchorProvider, LinuxTokenizer, LINUX_WHEEL
from .c2_production_gate import C2_MOCK, provider_mode
from .c2_remote_provider import MockHttpPeer
from .c2_single_call_ledger import C2SingleCallLedger
from .wire_contract_registry import C2, WireSources, encode
from .wire_contract_session import WireSession

_PUBLIC = Path("/fixtures")
_TRUST = Path("/run/c2-trust")
_SECRET = Path("/run/c2-secret/credential")
STATE = Path("/state")
SOURCES = WireSources(
    _PUBLIC / "next15.zip", _PUBLIC / "next17.zip", _PUBLIC / "next21.zip", _PUBLIC / "c2-request.json"
)


@dataclass(frozen=True, slots=True)
class DockerC2Worker:
    directory: Path
    anchor: FileTrustAnchorProvider = FileTrustAnchorProvider(_TRUST / "trust.json", _TRUST / "issuer.pub")
    profile: Path = _TRUST / "profile.json"

    def open_session(self, now):
        session = WireSession(self.directory / "wire.sqlite", SOURCES, C2)
        verifier = self.anchor.load(now=now)
        ledger = C2SingleCallLedger(self.directory / "wire-native.sqlite", SOURCES.wp21, verifier)
        return session, ledger

    def execute(self, payload, controller_pin, reply, *, fault="", mode=C2_MOCK):
        provider_mode(mode)
        now = int(time.time())
        session, ledger = self.open_session(now)
        packet = encode(C2, "SINGLE", SOURCES)
        session.start(packet.request_id)
        session.check_authority(packet.request_id, session.contract.authorization_scope, payload,
                                controller_pin, now=now, c2_verifier=ledger.verifier)
        session.check_wire(packet.request_id, packet.body)
        session.reserve(packet.request_id)
        credentials = FileCredentialProvider(ledger.verifier, self.profile, _SECRET, ledger.claim_credential)
        result = session.run_c2_mock(packet.request_id, packet.body, payload, controller_pin, now=now,
                                    ledger=ledger, credential_reader=credentials,
                                    transport=MockHttpPeer(reply, fault),
                                    tokenizer_runtime=LinuxTokenizer(_PUBLIC / LINUX_WHEEL, _PUBLIC / "runtime"))
        return {"remote": result, "route": session.inspect(packet.request_id), "ledger": ledger.snapshot()}

    def recover(self, request_id):
        session, ledger = self.open_session(int(time.time()))
        return session.recover_c2(request_id, ledger)
