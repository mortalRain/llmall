"""Network-free Worker entry point for the isolated Linux runtime."""
import os
import sys

import httpx
from pydantic import Field

from .container_worker import CHECKPOINT_ORIGIN, TASK_LIMIT, TOOL_ORIGIN, SupervisorTransport, read_frame, write_frame
from .container_worker import execute_task_frame
from .worker import Envelope, SyntheticReport, USER_ID, run


EXACT_SHOPS = ("707", "708", "709", "717", "718", "719")
TASK_FIELDS = {"task_id", "run_id", "generation_id", "fence", "shops", "start", "end"}


class SyntheticEnvelope(Envelope):
    shops: list[USER_ID] = Field(min_length=6,max_length=6)


def execute(reader, writer):
    if os.environ.get("MERCHANT_MODEL_MODE") != "mock":
        raise ValueError("WP15 requires offline mock environment")
    frame=read_frame(reader,TASK_LIMIT)
    task=frame.get("task")
    # The regular merchant graph has its own typed one-to-three-shop envelope.
    if isinstance(task, dict) and "question" in task and isinstance(task.get("shops"), list) and 1 <= len(task["shops"]) <= 3:
        execute_task_frame(frame,reader,writer)
        return
    if (set(frame)!={"kind","task"} or frame["kind"]!="task" or not isinstance(task,dict)
        or set(task)!=TASK_FIELDS or task["shops"]!=list(EXACT_SHOPS)):
        raise ValueError("WP15 requires the exact six-shop fixture envelope")
    envelope=SyntheticEnvelope.model_validate({
        **task,"tool_base":TOOL_ORIGIN,"tool_token":"_"*32,
        "checkpoint_base":CHECKPOINT_ORIGIN,"checkpoint_token":"_"*32,
    })
    transport=SupervisorTransport(envelope,reader,writer)
    with httpx.Client(transport=transport,follow_redirects=False,trust_env=False) as client:
        result=run(envelope,client,report_type=SyntheticReport)
    write_frame(writer,{"kind":"result","report":result["report"],"checkpoint_id":result["saved_checkpoint"]})


if __name__=="__main__":
    try:
        execute(sys.stdin.buffer,sys.stdout.buffer)
    except (ValueError,TypeError,KeyError,httpx.HTTPError):
        print("wp15_synthetic_worker_rejected",file=sys.stderr,flush=True)
        sys.exit(2)
    else:
        print("wp15_synthetic_worker_completed",file=sys.stderr,flush=True)
