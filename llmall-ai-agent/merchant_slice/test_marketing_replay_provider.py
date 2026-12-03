"""C1 cold replay must remain independent of transport and credentials."""
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3

import pytest

from merchant_slice import model_provider
from merchant_slice.marketing_replay_provider import fixture_envelope, request_binding, run, record_verdict

ARCHIVE = Path(os.environ.get(
    "WP54_C1_WP21_ARCHIVE",
    "D:/codex/Chat/2026-11-11/referenced-chatgpt-conversation-this-is-an-2/"
    "outputs/AGENT-NEXT-21-WP17-R3-EVIDENCE.zip",
))

@pytest.fixture
def request_data():
    return {
        "publication": {
            "taskId":"ac88711d-16ad-4013-8fb3-b2a5cb34fc28",
            "portfolioRunId":"15a61876-2d4d-42d8-a3c7-72713a0200b3",
            "datasetHash":"0"*64, "reportHash":"1"*64, "projectionHash":"2"*64,
        },
        "shopPlans":[{"shopId":"101","evidenceId":"order-cohort-1"}],
    }


def settings(tmp_path, request, response, *, hit=True):
    binding = request_binding(request)
    text = json.dumps({"fixtureVersion":"NEXT54-C1-REPLAY-V1",
                       "responses":{binding["inputHash"]:response} if hit else {}})
    fixture = tmp_path/"fixture.json"
    fixture.write_text(text, encoding="utf-8")
    return {"archive":str(ARCHIVE),"fixture":str(fixture),
            "fixtureSha256":hashlib.sha256(text.encode()).hexdigest(),
            "scratch":str(tmp_path)}


def test_immutable_reply_and_ledger_without_connect(tmp_path, monkeypatch, request_data):
    require_archive()
    def never(*_args, **_kwargs):
        pytest.fail("REPLAY tried opening a socket")
    monkeypatch.setattr(model_provider, "LiveProvider", never)
    monkeypatch.setattr(socket, "socket", never)
    monkeypatch.setattr(socket, "create_connection", never)
    monkeypatch.setattr(socket, "getaddrinfo", never)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-env-value")
    incoming = {"requestId":"example", "item":"captured fixture"}
    cfg = settings(tmp_path, request_data, fixture_envelope(incoming))
    result = run(request_data, cfg)
    assert result["payload"] == incoming
    audit = result["audit"]
    assert audit["requestStatus"] == "REPLAY_DECODED"
    assert (audit["replayMode"], audit["finishReason"], audit["usageSource"]) == ("REPLAY", "stop", "NOT_EXECUTED")
    assert audit["actualInputTokens"] == audit["actualOutputTokens"] == audit["actualCost"] == 0
    assert audit["responseHash"] and audit["fixtureHash"]
    assert audit["promptHash"] == request_binding(request_data)["promptHash"]
    record_verdict(cfg, audit, True)
    with sqlite3.connect(tmp_path/"model-replay.sqlite") as ledger:
        assert ledger.execute("SELECT state,usage_status FROM net_calls").fetchall() == [
            ("BUDGET_RELEASED", "CONFIRMED_NOT_SENT")]
        assert ledger.execute("SELECT request_id FROM marketing_replay_calls").fetchall() == [(audit["requestId"],)]
        assert ledger.execute("SELECT verdict FROM marketing_replay_verdicts").fetchall() == [("ACCEPTED",)]
        record = ledger.execute("SELECT record_json FROM marketing_replay_calls").fetchone()[0]
        assert "captured fixture" not in record and "fixture-env-value" not in record
    assert run(request_data, cfg) == result


@pytest.mark.parametrize("content,finish,hit,reason", [
    ('{"a":1,"a":2}',"stop",True,"MODEL_FORMAT_INVALID"),
    ('{',"length",True,"FINISH_length"),
    ('{',"stop",False,"REPLAY_MISS"),
])
def test_rejections_are_bounded_and_not_returned(tmp_path, request_data, content, finish, hit, reason):
    require_archive()
    result = run(request_data, settings(tmp_path, request_data, fixture_envelope(content, finish=finish), hit=hit))
    assert result["payload"] is None
    assert result["audit"]["requestStatus"]=="REPLAY_REJECTED"
    assert result["audit"]["reason"]==reason
    assert result["audit"]["responseHash"] is None


def test_fixture_tamper_and_out_of_scope_ledger_fail_closed(tmp_path, request_data):
    require_archive()
    config = settings(tmp_path, request_data, fixture_envelope({"x":1}))
    bad = {**config, "ledger":str(tmp_path.parent/"outside.sqlite")}
    with pytest.raises(ValueError, match="REPLAY_LEDGER_PATH"):
        run(request_data, bad)
    with pytest.raises(ValueError, match="REPLAY_MODE_FORBIDDEN"):
        run(request_data, {**config, "mode":"LIVE"})
    Path(config["fixture"]).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="REPLAY_FIXTURE_HASH"):
        run(request_data, config)
    assert not (tmp_path/"model-replay.sqlite").exists()


def test_archive_tamper_prevents_initialization(tmp_path, request_data):
    config = settings(tmp_path, request_data, fixture_envelope({"x":1}))
    missing_pin = tmp_path/"unpinned.zip"
    missing_pin.write_bytes(b"not the sealed archive")
    with pytest.raises(ValueError, match="REPLAY_ARCHIVE_HASH"):
        run(request_data, {**config, "archive":str(missing_pin)})
    assert not (tmp_path/"model-replay.sqlite").exists()


def test_terminal_verdict_cannot_be_replaced_or_moved(tmp_path, request_data):
    require_archive()
    cfg = settings(tmp_path, request_data, fixture_envelope({"x":1}))
    result = run(request_data, cfg)
    audit = result["audit"]
    record_verdict(cfg, audit, False)
    record_verdict(cfg, audit, False)
    with pytest.raises(ValueError, match="REPLAY_VERDICT_BINDING"):
        record_verdict(cfg, audit, True)
    with pytest.raises(ValueError, match="REPLAY_VERDICT_BINDING"):
        record_verdict(cfg, {**audit, "finishReason":"other"}, False)
    with sqlite3.connect(tmp_path/"model-replay.sqlite") as ledger:
        with pytest.raises(sqlite3.IntegrityError, match="IMMUTABLE"):
            ledger.execute("DELETE FROM marketing_replay_calls")
        assert ledger.execute("SELECT verdict FROM marketing_replay_verdicts").fetchall() == [("REJECTED",)]


def require_archive():
    if not ARCHIVE.is_file():
        pytest.skip("set WP54_C1_WP21_ARCHIVE to the sealed WP21 archive")
