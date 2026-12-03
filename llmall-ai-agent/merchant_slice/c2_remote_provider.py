"""C2 RemoteProvider profile. The C4 release has only a synthetic transport outlet."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import time
from types import MethodType, ModuleType
from zipfile import ZipFile

from .c2_authority import OfflineCredentialReader
from .c2_linux_runtime import FileCredentialProvider, LinuxTokenizer
from .c2_mock_executor import bind_request, estimate_wire_tokens
from .c2_response_identity import TransportReceipt, decode_supplier_response
from .c2_single_call_ledger import C2SingleCallLedger
from .marketing_model_contract import MarketingModelError, validate_output
from .marketing_replay_provider import ARCHIVE_HASH, MAX_ARCHIVE_BYTES, _bounded_read, _sealed_runtime
from .model_provider import ModelFailure, parse_object

MODE = "C2_SINGLE_CALL_V1"
_MOCK_ENDPOINT = "https://127.0.0.1:1/chat/completions"


class RemoteMockError(ValueError):
    """Only fixed, safe diagnostics."""


@dataclass(slots=True)
class MockHttpPeer:
    response: bytes = field(repr=False)
    fault: str = ""
    exchanges: int = field(default=0, init=False)


class _MemoryConnection:
    """Minimal socket interface for the existing HttpTransport and HTTP parser."""

    def __init__(self, peer, wire, credential):
        self._peer = peer
        self._wire = wire
        self._credential = credential
        self._request = bytearray()

    def sendall(self, data):
        self._request.extend(data)
        headers, separator, body = self._request.partition(b"\r\n\r\n")
        expected_header = ("Authorization: Bearer " + self._credential).encode("ascii")
        if (self._peer.exchanges or not separator or not self._wire.startswith(body)
                or not headers.startswith(b"POST /chat/completions HTTP/1.1\r\n")
                or headers.split(b"\r\n").count(expected_header) != 1):
            raise RemoteMockError("C2_MOCK_HTTP_REQUEST_INVALID")
        if len(body) < len(self._wire):
            return
        self._request.clear()
        self._peer.exchanges += 1
        if self._peer.fault == "timeout":
            raise TimeoutError

    def makefile(self, mode):
        if self._peer.exchanges != 1:
            raise RemoteMockError("C2_MOCK_HTTP_REQUEST_INVALID")
        if self._peer.fault == "hang":
            time.sleep(60)
            raise TimeoutError
        response = self._peer.response
        return BytesIO(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                       + str(len(response)).encode("ascii") + b"\r\n\r\n" + response)

    def shutdown(self, how):
        pass

    def close(self):
        pass


@contextmanager
def reviewed_remote(archive):
    """Load the actual archived provider against its original pinned dependencies."""
    raw = _bounded_read(Path(archive), MAX_ARCHIVE_BYTES, "C2_REMOTE_ARCHIVE_LIMIT")
    if sha256(raw).hexdigest() != ARCHIVE_HASH:
        raise RemoteMockError("C2_REMOTE_ARCHIVE_MISMATCH")
    with ZipFile(BytesIO(raw)) as source, _sealed_runtime(str(archive)):
        name = "source/host/network_provider.py"
        remote = ModuleType("c4_reviewed_network_provider")
        exec(compile(source.read(name), name, "exec"), remote.__dict__)
        yield remote


def run_remote_mock(*, mode, receipt, request, wire, credential_profile_id, ledger,
                    credential_reader, transport, archive, tokenizer_runtime):
    if type(mode) is not str or mode != MODE:
        raise RemoteMockError("C2_REMOTE_MODE_REQUIRED")
    if (type(transport) is not MockHttpPeer or type(transport.response) is not bytes
            or transport.exchanges or transport.fault not in ("", "timeout", "hang")
            or type(credential_reader) not in (OfflineCredentialReader, FileCredentialProvider)
            or type(ledger) is not C2SingleCallLedger):
        raise RemoteMockError("C2_REMOTE_MOCK_ONLY")
    if (type(credential_reader) is FileCredentialProvider) != (type(tokenizer_runtime) is LinuxTokenizer):
        raise RemoteMockError("C2_REMOTE_MOCK_ONLY")
    claim = credential_reader._claim
    if (type(claim) is not MethodType or claim.__self__ is not ledger
            or claim.__func__ is not C2SingleCallLedger.claim_credential
            or credential_reader._verifier is not ledger.verifier):
        raise RemoteMockError("C2_CREDENTIAL_GATE_NOT_BOUND")

    with reviewed_remote(archive) as remote:
        # Only this specialization admits the commercial C2 profile. Its physical
        # outlet is an in-memory connection and cannot resolve or dial any host.
        class C2MockHttpTransport(remote.HttpTransport):
            def _connect(self, config, url, deadline, cancel):
                if config is not loopback_config or url.hostname != "127.0.0.1":
                    raise RemoteMockError("C2_MOCK_HTTP_BOUNDARY")
                return self.connection

        class C2RemoteProvider(remote.RemoteProvider):
            def invoke(self, req, run_id, cancel=None):
                context = bind_request(req, wire, credential_profile_id)
                if context["portfolioRunId"] != run_id:
                    raise RemoteMockError("C2_REMOTE_RUN_MISMATCH")
                estimate = (tokenizer_runtime.estimate(wire, archive)
                            if type(tokenizer_runtime) is LinuxTokenizer
                            else estimate_wire_tokens(wire, archive, tokenizer_runtime))
                if not 1 <= estimate <= 8192:
                    raise RemoteMockError("C2_TOKEN_ESTIMATE_OUTSIDE_LIMIT")
                binding = self.ledger.begin(receipt, context, wire, now=int(time.time()))
                try:
                    credential = self.credentials.read(receipt, context, wire, now=int(time.time()))
                    self.transport.connection = _MemoryConnection(transport, wire, credential)

                    def mark_sent():
                        self.ledger.verifier.verify(receipt, context, wire, now=int(time.time()))
                        self.ledger.mark_sent(binding, now=int(time.time()))

                    status, raw = self.transport.send(self.config, wire, credential, mark_sent, cancel)
                    if status != 200:
                        raise RemoteMockError("C2_REMOTE_HTTP_REJECTED")
                    observed = TransportReceipt.capture(binding, wire, raw, datetime.now(timezone.utc))
                    response = decode_supplier_response(raw, authorization=binding, transport=observed,
                                                        archive_path=archive, credential=credential)
                    self.ledger.receive(binding, response, raw)
                    self.ledger.settle(binding)
                    try:
                        outcomes = validate_output(req, parse_object(response.output))
                    except (MarketingModelError, ModelFailure):
                        outcomes = {}
                    return {"status": "SETTLED", "transport": "MOCK_TRANSPORT",
                            "realModelRequests": 0, "sendAttempts": transport.exchanges,
                            "localTokenEstimate": estimate, "supplier": response.public_record(),
                            "businessOutcomes": outcomes}
                except remote.TransportFailure:
                    self.ledger.close()
                    state = self.ledger.recover()["status"]
                    return {"status": state, "transport": "MOCK_TRANSPORT",
                            "realModelRequests": 0, "sendAttempts": transport.exchanges}
                except Exception:
                    self.ledger.close()
                    self.ledger.recover()
                    raise
                finally:
                    self.ledger.close()

        # The signed wire still contains the C2 model and is bound to the vendor
        # endpoint. The loopback URL is used only by the sealed HTTP encoder
        # against the memory peer. No C2 profile is passed to stock network send.
        loopback_config = remote.NetworkConfig(
            _MOCK_ENDPOINT, mode="TEST", endpoint_path="/chat/completions",
            allowed_endpoints=(_MOCK_ENDPOINT,), timeout_seconds=1,
        )
        provider = C2RemoteProvider(loopback_config, credential_reader, ledger,
                                    transport=C2MockHttpTransport())
        return provider.invoke(request, request["publication"]["portfolioRunId"])
