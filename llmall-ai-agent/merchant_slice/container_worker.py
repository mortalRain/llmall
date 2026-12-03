"""MOCK_ONLY Worker with a bounded, network-free stdio transport."""
import json
import os
import sys

import httpx

from .model_provider import MockProvider, ModelFailure
from .reasoning import run_reasoning
from .worker import Envelope, LIMIT, run

FRAME_LIMIT = 300_000
TASK_LIMIT = 32_768
TOOL_ORIGIN = "http://127.0.0.1:1"
CHECKPOINT_ORIGIN = "http://127.0.0.1:2"


def read_frame(stream, limit):
    data = stream.readline(limit + 1)
    if not data.endswith(b"\n") or len(data) > limit:
        raise ValueError("invalid input frame")
    obj = json.loads(data)
    if not isinstance(obj, dict):
        raise ValueError("object frame required")
    return obj


def write_frame(stream, obj):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(data) > FRAME_LIMIT:
        raise ValueError("output frame limit")
    stream.write(data)
    stream.flush()


class SupervisorTransport(httpx.BaseTransport):
    def __init__(self, task, reader, writer):
        self.task = task
        self.reader = reader
        self.writer = writer
        self.read = set()
        self.checkpoint = False

    def handle_request(self, request):
        for shop in self.task.shops:
            if (request.method == "GET" and str(request.url) == TOOL_ORIGIN + f"/internal/merchant-agent/tools/{shop}"
                    and shop not in self.read and not self.checkpoint and not request.content):
                self.read.add(shop)
                frame = {"kind": "tool", "shop": shop}
                break
        else:
            if (request.method != "POST" or str(request.url) != CHECKPOINT_ORIGIN + f"/checkpoint/{self.task.run_id}"
                    or self.checkpoint or len(self.read) != len(self.task.shops) or len(request.content) > LIMIT):
                raise ValueError("request is outside the task protocol")
            self.checkpoint = True
            frame = {"kind": "checkpoint", "body": request.content.decode("utf-8", "strict")}
        write_frame(self.writer, frame)
        response = read_frame(self.reader, FRAME_LIMIT)
        if (set(response) != {"status", "body"} or type(response["status"]) is not int
                or response["status"] not in {200, 403, 409, 503} or not isinstance(response["body"], str)):
            raise ValueError("invalid Supervisor response")
        body = response["body"].encode("utf-8")
        if len(body) > LIMIT:
            raise ValueError("Supervisor body limit")
        return httpx.Response(response["status"], content=body)


def execute(reader, writer):
    if os.environ.get("MERCHANT_MODEL_MODE", "mock") != "mock":
        raise ValueError("live mode refused")
    execute_task_frame(read_frame(reader, TASK_LIMIT), reader, writer)


def execute_task_frame(request, reader, writer):
    if set(request) != {"kind", "task"} or request["kind"] != "task" or not isinstance(request["task"], dict):
        raise ValueError("invalid task frame")
    fields = {"task_id", "run_id", "generation_id", "fence", "shops", "start", "end", "question"}
    if set(request["task"]) - fields:
        raise ValueError("unexpected task field")
    task = Envelope.model_validate(dict(
        request["task"], tool_base=TOOL_ORIGIN, tool_token="_" * 32,
        checkpoint_base=CHECKPOINT_ORIGIN, checkpoint_token="_" * 32,
    ))
    transport = SupervisorTransport(task, reader, writer)
    with httpx.Client(transport=transport, follow_redirects=False, trust_env=False) as client:
        provider = MockProvider()
        try:
            result = run(task, client) if task.question is None else run_reasoning(task, client, provider)
        except ModelFailure as error:
            write_frame(writer, {"kind": "result", "failure": error.code, "usage": provider.usage.snapshot()})
            return
    write_frame(writer, {"kind": "result", "report": result["report"], "checkpoint_id": result["saved_checkpoint"]})


if __name__ == "__main__":
    try:
        execute(sys.stdin.buffer, sys.stdout.buffer)
    except (ValueError, TypeError, KeyError, httpx.HTTPError):
        print("merchant_container_worker_failed", file=sys.stderr)
        sys.exit(2)
