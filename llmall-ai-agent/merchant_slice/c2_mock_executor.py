"""C2 single-call rehearsal. The only transport admitted here is in-memory MOCK."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import sys
import time
from zipfile import ZipFile

if __package__:
    from .marketing_model_contract import validate_output, MarketingModelError
    from .marketing_replay_provider import ARCHIVE_HASH, request_binding, canonical
    from .model_provider import parse_object, ModelFailure
else:
    from marketing_model_contract import validate_output, MarketingModelError
    from marketing_replay_provider import ARCHIVE_HASH, request_binding, canonical
    from model_provider import parse_object, ModelFailure


class RehearsalError(ValueError):
    """A fixed local error code safe for test audit."""


@dataclass(slots=True)
class MockTransport:
    response: bytes = field(repr=False)
    simulate_timeout: bool = False
    attempts: int = field(default=0, init=False)

    def exchange(self, wire, credential):
        if self.attempts or not wire or not credential:
            raise RehearsalError("MOCK_TRANSPORT_UNAUTHORIZED")
        self.attempts += 1
        if self.simulate_timeout:
            raise TimeoutError("MOCK_TIMEOUT_UNKNOWN")
        return self.response


def bind_request(request, wire, credential_profile_id):
    summary = request_binding(request)
    if wire != canonical({
        "model":"deepseek-flash","messages":summary["messages"],"max_tokens":3072,
        "stream":False,"response_format":{"type":"json_object"},"thinking":{"type":"disabled"},
    }):
        raise RehearsalError("C2_WIRE_PROTOCOL_MISMATCH")
    pub = request["publication"]
    return {
        "requestId":summary["requestId"], "taskId":pub["taskId"], "portfolioRunId":pub["portfolioRunId"],
        "provider":"DeepSeek", "model":"deepseek-flash", "endpoint":"https://api.deepseek.com/chat/completions",
        "inputHash":summary["inputHash"], "promptHash":summary["promptHash"], "datasetHash":pub["datasetHash"],
        "reportHash":pub["reportHash"], "evidenceProjectionHash":pub["projectionHash"], "wireBodyHash":sha256(wire).hexdigest(),
        "promptVersion":summary["promptVersion"], "outputSchemaVersion":"marketing-strategy-output.v1",
        "credentialProfileId":credential_profile_id,
    }


def estimate_wire_tokens(wire, archive, tokenizer_runtime):
    # Check the imported tokenizer package against its sealed NEXT21 members.
    origin=Path(tokenizer_runtime).resolve(strict=True)
    pinned=Path(archive).read_bytes()
    if sha256(pinned).hexdigest()!=ARCHIVE_HASH:
        raise RehearsalError("C2_TOKENIZER_ARCHIVE_MISMATCH")
    from io import BytesIO
    with ZipFile(BytesIO(pinned)) as source:
        prefix="source/.runtime-libs/tokenizers/"
        approved={name[len("source/.runtime-libs/"):]:source.read(name)
                  for name in source.namelist() if name.startswith(prefix) and name.endswith((".py",".pyd"))}
        actual={file.relative_to(origin).as_posix():file for file in (origin/"tokenizers").rglob("*")
                if file.is_file() and file.suffix in {".py",".pyd"}}
        if not approved or set(actual)!=set(approved) or any(
            file.is_symlink() or not file.resolve().is_relative_to(origin) or file.read_bytes()!=approved[name]
            for name,file in actual.items()
        ):
            raise RehearsalError("C2_TOKENIZER_RUNTIME_MISMATCH")
        model=source.read("source/vendor/tokenizer.json")
    sys.path.insert(0,str(origin))
    try:
        tokenizer=import_module("tokenizers")
        if Path(tokenizer.__file__).resolve()!=actual["tokenizers/__init__.py"].resolve():
            raise RehearsalError("C2_TOKENIZER_IMPORT_MISMATCH")
        return len(tokenizer.Tokenizer.from_str(model.decode("utf-8")).encode(
            wire.decode("utf-8"),add_special_tokens=False).ids)+256
    finally:
        sys.path.pop(0)


def run_mock(*, receipt, request, wire, credential_profile_id, ledger, credential_reader, transport, archive,
             tokenizer_runtime):
    """Commit MOCK state with the same signed request, before touching the mock transport."""
    if __package__:
        from .c2_response_identity import TransportReceipt, decode_supplier_response
        from .c2_authority import OfflineCredentialReader
        from .c2_single_call_ledger import C2SingleCallLedger
    else:
        from c2_response_identity import TransportReceipt, decode_supplier_response
        from c2_authority import OfflineCredentialReader
        from c2_single_call_ledger import C2SingleCallLedger

    if type(transport) is not MockTransport or type(credential_reader) is not OfflineCredentialReader or type(ledger) is not C2SingleCallLedger:
        raise RehearsalError("C2_MOCK_TRANSPORT_REQUIRED")
    if (credential_reader._claim != ledger.claim_credential
            or credential_reader._verifier is not ledger.verifier):
        raise RehearsalError("C2_CREDENTIAL_GATE_NOT_BOUND")
    context=bind_request(request,wire,credential_profile_id)
    estimated_input_tokens=estimate_wire_tokens(wire,archive,tokenizer_runtime)
    if not 1 <= estimated_input_tokens <= 8192:
        raise RehearsalError("C2_TOKEN_ESTIMATE_OUTSIDE_LIMIT")
    binding=ledger.begin(receipt,context,wire,now=int(time.time()))
    try:
        credential=credential_reader.read(receipt,context,wire,now=int(time.time()))
        ledger.mark_sent(binding,now=int(time.time()))
        raw=MockTransport.exchange(transport,wire,credential)
        receipt_time=datetime.now(timezone.utc)
        received=TransportReceipt.capture(binding,wire,raw,receipt_time)
        response=decode_supplier_response(raw,authorization=binding,transport=received,archive_path=archive,
                                          credential=credential)
        ledger.receive(binding,response,raw)
        ledger.settle(binding)
        try:
            outcomes=validate_output(request,parse_object(response.output))
        except (MarketingModelError,ModelFailure):
            outcomes={}
        return {"transport":"MOCK_TRANSPORT","sendAttempts":transport.attempts,
                "status":"SETTLED","supplier":response.public_record(),"businessOutcomes":outcomes,
                "localTokenEstimate":estimated_input_tokens,"realModelRequests":0}
    except TimeoutError:
        ledger.close()
        ledger.recover()
        return {"transport":"MOCK_TRANSPORT","sendAttempts":transport.attempts,
                "status":"UNKNOWN_DELIVERY","realModelRequests":0}
    except ValueError:
        ledger.close()
        ledger.recover()
        raise
    finally:
        ledger.close()
