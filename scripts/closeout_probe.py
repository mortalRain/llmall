"""Seal replay and exercise native trade inside the isolated Closeout R1 network."""

import argparse
import json
import time
from urllib.parse import urlsplit
from urllib.request import BaseHandler, build_opener, install_opener

import httpx

from next57_probe import TOP, check, dump, key, seal
from exercise_trade import login, run


def read(name):
    return json.loads((TOP / name).read_bytes())


def seal_browser_report():
    browser = read("BROWSER-TASK.json")
    conversation = browser["conversationId"]
    task = browser["taskId"]
    events = []
    with httpx.Client(base_url="http://gateway:8080", timeout=16, trust_env=False) as http:
        owner = login("next56-fixture-owner")

        def request(method, path, expected, *, token=owner, **kwargs):
            response = http.request(method, path, headers={"Authorization": token}, **kwargs)
            events.append({"method": method, "path": path, "status": response.status_code,
                           "traceId": response.headers.get("x-trace-id")})
            dump("PROBE-HTTP.json", events)
            if response.status_code not in expected:
                check(response, expected, path)
            return response

        deadline = time.monotonic() + 85
        while time.monotonic() < deadline:
            detail = request("GET", f"/merchant-agent/tasks/{task}", {200}).json()
            if detail["state"] == "SUCCEEDED":
                break
            if detail["state"] in {"FAILED", "UNKNOWN", "CANCELED", "CANCELLED"}:
                raise RuntimeError(f"Analysis reached terminal state {detail['state']}")
            time.sleep(1)
        else:
            raise RuntimeError("Analysis result was unavailable before the replay sealing deadline")

        report = detail["report"]
        shop_ids = {shop["shop_id"] for shop in report["shops"]}
        assert report["task_id"] == task and shop_ids == {"707", "708", "709"}
        evidence = {item["id"]: item for row in report["shops"] for item in row["items"]}
        assert report["findings"] and evidence, "Analysis has no verified findings or evidence"
        for finding in report["findings"]:
            assert finding["evidence_ids"], "A finding has no evidence references"
            permitted = {finding["shop_id"], finding.get("comparison_shop_id")}
            assert all(evidence[identifier]["shop_id"] in permitted for identifier in finding["evidence_ids"])
        dump("REPORT.json", report)
        dump("TOOL-CALL-TRACE.json", {
            "taskId": task, "threadId": browser["threadId"], "reportRunId": report["run_id"],
            "publishedPlan": report["plan"], "analysisModelUsage": report.get("model_usage"),
            "findings": report["findings"], "evidence": list(evidence.values()),
        })
        seal(report)

        base = "/merchant-agent/copilot/conversations"
        other = login("next56-fixture-buyer1")
        request("GET", f"{base}/{conversation}", {403, 404}, token=other)
        request("POST", base, {400, 403, 404, 422}, json={"shopIds": ["710"]})
        request("POST", base, {400}, json={"shopIds": ["707", "708", "709", "710"]})
        response = http.post("/merchant-agent/tasks", headers={"Authorization": owner, "Idempotency-Key": key()},
                             json={"shopIds": ["707", "708"], "question": "分析最近一周",
                                   "marketingFixture": "UNREGISTERED-CLOSEOUT"})
        events.append({"step": "DENY_UNREGISTERED_SOURCE", "method": "POST", "path": "/merchant-agent/tasks",
                       "status": response.status_code, "traceId": response.headers.get("x-trace-id")})
        dump("PROBE-HTTP.json", events)
        check(response, {400}, "Unregistered research fixture")
        request("POST", f"{base}/{conversation}/actions", {403, 404}, token=other,
                json={"messageId": key(), "action": "APPROVE", "binding": {
                    "proposalId": "00000000-0000-0000-0000-000000000001", "proposalVersion": 1,
                    "proposalContentHash": "a"*64}})


def trade():
    browser = read("BROWSER-TASK.json")
    approval = read("OWNER-APPROVAL.json")
    publication = read("BROWSER-PUBLICATION.json")["publication"]
    assert publication["status"] == "SYNTHETIC_CAMPAIGN_PUBLISHED"
    assert publication["proposalId"] == approval["proposalId"]
    binding = publication["taskBinding"]
    assert binding["taskId"] == browser["taskId"]
    assert binding["ownerDecisionId"] == approval["approval"]["eventId"]
    events = []

    class TraceGateway(BaseHandler):
        def http_response(self, request, response):
            events.append({"method": request.get_method(), "path": urlsplit(request.full_url).path,
                           "status": response.status, "traceId": response.headers.get("x-trace-id")})
            return response

    install_opener(build_opener(TraceGateway()))
    try:
        orders = run(publication["voucherId"], "708", item_id="570708", verify_balances=True)
    finally:
        dump("TRADE-HTTP.json", events)
    assert len(orders) == 2 and {order["scenario"] for order in orders} == {"redeem", "refund"}
    dump("CAMPAIGN-EXECUTION.json", {"conversationId": browser["conversationId"],
                                      "threadId": browser["threadId"],
                                      "publication": publication, "orders": orders})


def revoke_owner():
    approval = read("OWNER-APPROVAL.json")
    assert approval["approval"]["actorUserId"] == "5603"
    detail = f"/merchant-agent/copilot/conversations/{approval['conversationId']}"
    staff = "/shops/708/staff"
    events = []
    owner = login("next56-fixture-owner")
    replacement = login("next56-fixture-buyer1")
    with httpx.Client(base_url="http://gateway:8080", timeout=16, trust_env=False) as http:
        def request(label, method, route, token, expected, **kwargs):
            response = http.request(method, route, headers={"Authorization": token}, **kwargs)
            events.append({"step": label, "method": method, "path": route, "status": response.status_code,
                           "traceId": response.headers.get("x-trace-id")})
            dump("ROLE-REVOCATION.json", {"beforeApprovalCheckpointId": approval["checkpointId"],
                                         "proposalId": approval["proposalId"], "requests": events})
            if response.status_code not in expected:
                check(response, expected, label)
            return response

        request("ADD_REPLACEMENT_OWNER", "POST", staff, owner, {200, 204}, json={"userId": "5601", "role": "OWNER"})
        try:
            request("DEMOTE_APPROVING_OWNER", "PUT", f"{staff}/5603", replacement, {200, 204},
                    json={"role": "MANAGER"})
            demoted = request("READ_AFTER_DEMOTION", "GET", detail, owner, {200}).json()
            assert not demoted.get("campaign") and not demoted["proposal"]["canDecide"]
            assert demoted["isolatedPublicationAvailable"] is False
            denied = request("DENY_RESUME_AFTER_DEMOTION", "POST", f"{detail}/actions", owner, {200, 403, 404},
                             json={"messageId": key(), "action": "RESUME", "binding": {
                                 "proposalId": approval["proposalId"], "proposalVersion": approval["proposalVersion"],
                                 "proposalContentHash": approval["proposalHash"]}})
            if denied.status_code == 200:
                body = denied.json()
                assert body["error"] == "OWNER_REQUIRED" and not body.get("campaign")
                assert body["checkpointId"] == approval["checkpointId"] and body["stage"] == "REVALIDATE"
                events[-1].update(error=body["error"], stage=body["stage"], campaignPresent=False)
            request("REMOVE_SCOPE_ACCESS", "PUT", f"{staff}/5603", replacement, {200, 204},
                    json={"role": "STAFF"})
            request("DENY_HISTORY_DETAIL_AFTER_SCOPE_REVOCATION", "GET", detail, owner, {403, 404})
            after = request("LIST_AFTER_SCOPE_REVOCATION", "GET", "/merchant-agent/copilot/conversations", owner, {200}).json()
            assert all(row["conversationId"] != approval["conversationId"] for row in after)
        finally:
            request("RESTORE_APPROVING_OWNER", "PUT", f"{staff}/5603", replacement, {200, 204},
                    json={"role": "OWNER"})
            request("REMOVE_REPLACEMENT_OWNER", "DELETE", f"{staff}/5601", owner, {200, 204})
        restored = request("READ_AFTER_RESTORE", "GET", detail, owner, {200}).json()
        assert restored["proposal"]["canDecide"] and not restored.get("campaign")
        assert restored["checkpointId"] == approval["checkpointId"]
        dump("ROLE-REVOCATION.json", {"approvalCheckpointId": approval["checkpointId"],
                                     "proposalId": approval["proposalId"], "requests": events, "passed": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    operations = {"seal": seal_browser_report, "revoke": revoke_owner, "trade": trade}
    parser.add_argument("stage", choices=operations)
    stage = parser.parse_args().stage
    operations[stage]()
