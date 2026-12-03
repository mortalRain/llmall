"""Isolated post-commit discovery, bounded leasing, and ledger derivation."""
from hashlib import sha256
import json
import os
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

import httpx
import psycopg
from psycopg.rows import dict_row

from marketing_contract import decode
from financial_evidence_bundle import CONTRACT as FINANCIAL_CONTRACT, KEY as FINANCIAL, bundle, decode_extension
from synthetic_order_line_allocation import validate_source, sample_status
from marketing_projection import hashed
from merchant_contribution_ledger import require
from synthetic_contribution_ledger_builder import SyntheticContributionLedgerBuilder, verify_operating_orders

JOB="contribution.contribution_publication_job"
SOURCE="contribution.financial_source"
CHANNEL="wp14_synthetic_report_published"
ATTEMPTS=3
FINISHED=("PUBLISHED","FAILED_FINAL","NEEDS_EVIDENCE")

def audit(event,**details):
    print(json.dumps({"event":event,**details},sort_keys=True),flush=True)


class Coordinator:
    def __init__(self,settings):
        self.linux=os.environ.get("WP15_RUNTIME_PROFILE")=="wp15-isolated"
        if (not self.linux and os.environ.get("WP14_RUNTIME_PROFILE")!="wp14-isolated") or settings["scope"]!="SYNTHETIC_ONLY":
            raise ValueError("CONTRIBUTION_LIFECYCLE_PROFILE_DENIED")
        allowed={"ops":"postgres-ops","ledger":"postgres-ledger"} if self.linux else {"ops":"127.0.0.1","ledger":"127.0.0.1"}
        if any(settings[target]["host"]!=host for target,host in allowed.items()):
            raise ValueError("Expected isolated DB")
        origin=urlsplit(settings["broker"])
        if (origin.scheme!="http" or origin.hostname!=("broker" if self.linux else "127.0.0.1")
                or origin.username is not None or origin.path or origin.query or origin.fragment):
            raise ValueError("Expected isolated Broker")
        self.settings=settings
        self.owner=uuid.uuid4()
        self.builder=SyntheticContributionLedgerBuilder()
        self.http=httpx.Client(timeout=3,trust_env=False)
        self.fault=settings.get("fault") or {}

    def connect(self,target):
        return psycopg.connect(**self.settings[target],connect_timeout=2,autocommit=True,row_factory=dict_row)

    def barrier(self,point,job):
        if self.fault.get("point")==point and str(job["task_id"])==self.fault.get("task") and str(job["shop_id"])==self.fault.get("shop"):
            audit("BARRIER",point=point,task=str(job["task_id"]),shop=job["shop_id"])
            time.sleep(50)

    def read_report(self,task,shop,ops):
        return ops.execute("""SELECT t.task_id,t.run_id,t.task_owner_user_id as actor,s.generation_id,s.fence,
                s.checkpoint_id,encode(s.report_hash,'hex') as report_hash,s.report,
                t.input_binding->>'marketingFixtureHash' as operating_hash,t.input_binding->'shops' as shops, t.input_binding as binding
            FROM ops.ops_task t JOIN ops.ops_merchant_report_staging s USING(task_id)
            JOIN ops.ops_task_result r ON r.task_id=s.task_id AND r.generation_id=s.generation_id
            AND r.fence=s.fence AND r.artifact_hash=s.report_hash
            JOIN ops.ops_task_shop sh ON sh.task_id=t.task_id AND sh.shop_id=%s
            WHERE t.task_id=%s AND t.state='SUCCEEDED'""",(shop,task)).fetchone()

    def scan(self,ops,ledger,task=None,mode="RECOVERY_SCAN"):
        waiting=ledger.execute(f"""SELECT source.task_id,source.run_id,source.shop_id,source.actor_id,
               source.operating_dataset_hash,source.dataset_hash
           FROM {SOURCE} source LEFT JOIN {JOB} j USING(task_id,shop_id)
           WHERE j.job_id IS NULL AND (%s::uuid IS NULL OR source.task_id=%s)
           ORDER BY source.task_id,source.shop_id""",(task,task)).fetchall()
        for item in waiting:
            report=self.read_report(item["task_id"],item["shop_id"],ops)
            if not report or self.linux != (report["binding"].get("financialEvidenceContract")==FINANCIAL_CONTRACT):
                continue
            if (report["run_id"],report["actor"],report["operating_hash"])!=(item["run_id"],item["actor_id"],item["operating_dataset_hash"]):
                audit("INTAKE_BINDING_REJECTED",task=str(item["task_id"]),shop=item["shop_id"])
                continue
            values=(report["task_id"],report["run_id"],item["shop_id"],report["report_hash"],uuid.UUID(report["checkpoint_id"]),
                    report["generation_id"],item["dataset_hash"],report["fence"])
            inserted=ledger.execute(f"""INSERT INTO {JOB}
                 (task_id,run_id,shop_id,report_hash,checkpoint_id,generation_id,dataset_hash,fence_token)
                 VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(task_id,shop_id) DO NOTHING RETURNING job_id""",values).fetchone()
            if inserted:
                audit("DISCOVERED",via=mode,task=str(item["task_id"]),shop=item["shop_id"])
                self.barrier("AFTER_DISCOVERY",item)

    def claim(self,ledger):
        ledger.execute(f"""UPDATE {JOB} SET state='FAILED_FINAL',error_code='ATTEMPTS_EXHAUSTED',
            lease_owner=NULL,lease_until=NULL,updated_at=clock_timestamp()
            WHERE state IN ('BUILDING','READY') AND lease_until<=clock_timestamp() AND attempt_count>=3""")
        return ledger.execute(f"""WITH next AS (
            SELECT job_id FROM {JOB} WHERE attempt_count<3 AND
                (state IN ('DISCOVERED','RETRYABLE_FAILURE') OR
                   (state IN ('BUILDING','READY') AND lease_until<=clock_timestamp()))
            ORDER BY fence_token,shop_id FOR UPDATE SKIP LOCKED LIMIT 1)
         UPDATE {JOB} j SET state='BUILDING',attempt_count=j.attempt_count+1,lease_owner=%s,
             lease_until=clock_timestamp()+interval '12 seconds',error_code=NULL,updated_at=clock_timestamp()
         FROM next WHERE j.job_id=next.job_id RETURNING j.*""",(self.owner,)).fetchone()

    def end_attempt(self,ledger,job,state,reason):
        return ledger.execute(f"""UPDATE {JOB} SET state=%s,error_code=%s,lease_owner=NULL,lease_until=NULL,
            updated_at=clock_timestamp() WHERE job_id=%s AND lease_owner=%s AND state IN ('BUILDING','READY')
            AND lease_until>clock_timestamp()""",(state,reason,job["job_id"],self.owner)).rowcount

    def owner_active(self,actor,shop):
        if self.linux:
            cfg=self.settings
            auth={"mysql":cfg["mysql"],"mysqlPassword":cfg["mysqlPassword"],"actor":actor,"shopId":shop}
            reply=subprocess.run([*cfg["javaCommand"],"--owner"],input=json.dumps(auth).encode(),capture_output=True,timeout=5)
            if reply.returncode:
                raise RuntimeError("OWNER_LOOKUP_UNAVAILABLE")
            return reply.stdout.strip().splitlines()[-1:]==[b"OWNER"]
        port=self.settings["mysqlPort"]
        sql=f"SELECT role FROM shop_staff WHERE user_id={int(actor)} AND shop_id={int(shop)}"
        reply=subprocess.run([self.settings["mysqlExecutable"],"--no-defaults","--protocol=tcp","-h","127.0.0.1",
                   "-P",str(port),"-u","fixture_read","--batch","--silent","--skip-column-names","llmall-shop"],
                   input=sql.encode(),capture_output=True,timeout=4,
                   env={**os.environ,"MYSQL_PWD":self.settings["mysqlPassword"]})
        if reply.returncode:
            raise RuntimeError("OWNER_LOOKUP_UNAVAILABLE")
        return reply.stdout.strip()==b"OWNER"

    def verify_report(self,job,record):
        require(record is not None,"REPORT_NOT_PUBLISHED")
        require(record["run_id"]==job["run_id"] and record["generation_id"]==job["generation_id"] and
                record["fence"]==job["fence_token"] and record["checkpoint_id"]==str(job["checkpoint_id"]) and
                record["report_hash"]==job["report_hash"],"REPORT_BINDING_MISMATCH")
        raw=bytes(record["report"])
        require(sha256(raw).hexdigest()==job["report_hash"],"REPORT_DIGEST_MISMATCH")
        body=json.loads(raw)
        response=self.http.get(self.settings["broker"]+"/checkpoint/"+str(job["run_id"])+"/"+str(job["checkpoint_id"]),
                    headers={"X-Checkpoint-Verify":self.settings["checkpointVerify"]})
        if response.status_code>=500:
            raise RuntimeError("CHECKPOINT_UNAVAILABLE")
        require(response.status_code==200,"CHECKPOINT_REJECTED")
        expected={"run_id":str(job["run_id"]),"generation_id":str(job["generation_id"]),"report_hash":job["report_hash"],
                  "task_id":str(job["task_id"]),"fence":job["fence_token"]}
        require(response.json()==expected,"CHECKPOINT_DIGEST_MISMATCH")
        return body

    def process(self,job,ops,ledger):
        task,shop=job["task_id"],job["shop_id"]
        audit("CLAIMED",task=str(task),run=str(job["run_id"]),shop=shop,attempt=job["attempt_count"],owner=str(self.owner),
              generationId=str(job["generation_id"]),fenceToken=job["fence_token"],datasetHash=job["dataset_hash"])
        self.barrier("AFTER_CLAIM",job)
        try:
            record=self.read_report(task,shop,ops)
            body=self.verify_report(job,record)
            item=ledger.execute(f"SELECT source_payload,actor_id FROM {SOURCE} WHERE task_id=%s AND shop_id=%s",(task,shop)).fetchone()
            require(item["actor_id"]==record["actor"] and self.owner_active(record["actor"],shop),"OWNER_REVOKED")
            view=ops.execute("SELECT ops.merchant_review_view(%s,%s,%s,%s::bigint[],ARRAY[]::bigint[],NULL::bigint) AS view",
                             (task,shop,record["actor"],[int(v) for v in record["shops"]])).fetchone()["view"]
            require(view is not None,"REPORT_AUTHORITY_UNAVAILABLE")
            review=max((row["reviewVersion"] for row in view["current"]),default=0)
            receipt={"taskId":str(task),"runId":str(job["run_id"]),"generationId":str(job["generation_id"]),
                  "reportHash":job["report_hash"],"checkpointId":str(job["checkpoint_id"]),"fence":job["fence_token"],
                  "datasetHash":record["operating_hash"],"shops":[str(v) for v in record["shops"]]}
            source=item["source_payload"]
            require(source["manifest"]["datasetHash"]==job["dataset_hash"],"SOURCE_JOB_BINDING_MISMATCH")
            bundle_hash=None
            if self.linux:
                bundle_hash,proof=self.financial_proof(body,record,ledger,receipt,shop)
                validate_source(source,proof)
                if sample_status(proof)=="NEEDS_EVIDENCE":
                    self.need_evidence(ledger,job,"PAID_SAMPLE_LT_30")
                    return
            else:
                capsule=body["marketingEvidence"]
                projection=decode({k:v for k,v in body.items() if k!="marketingEvidence"},capsule,record["operating_hash"])
                proof=next(x for x in projection["voucherCostLedgerEvidence"] if x["shopId"]==str(shop))
                verify_operating_orders(source,proof)
            result=self.builder.build(source,receipt,shop,review,bundle_hash=bundle_hash)
            if any(w["totalCOGS"] is None for w in result["windows"].values()):
                self.need_evidence(ledger,job,"COGS_MISSING")
                return
            ready=ledger.execute(f"""UPDATE {JOB} SET state='READY',updated_at=clock_timestamp()
                 WHERE job_id=%s AND lease_owner=%s AND state='BUILDING' AND lease_until>clock_timestamp()""",
                 (job["job_id"],self.owner)).rowcount
            require(ready==1,"CONTRIBUTION_LEASE_LOST")
            self.barrier("AFTER_BUILD",job)
            self.publish(job,result,review,hashed(view["current"]),record["actor"])
        except (ValueError,KeyError,TypeError,StopIteration,EOFError) as failure:
            reason=str(failure)
            if not (reason.isidentifier() and reason.isupper()):
                reason="SOURCE_INVALID"
            self.end_attempt(ledger,job,"FAILED_FINAL",reason)
            audit("FAILED_FINAL",task=str(task),shop=shop,reason=reason)
        except (RuntimeError,httpx.HTTPError,subprocess.TimeoutExpired) as failure:
            reason=str(failure) if isinstance(failure,RuntimeError) else "DEPENDENCY_UNAVAILABLE"
            if not (reason.isidentifier() and reason.isupper()):
                reason="DEPENDENCY_UNAVAILABLE"
            state="FAILED_FINAL" if job["attempt_count"]>=ATTEMPTS else "RETRYABLE_FAILURE"
            self.end_attempt(ledger,job,state,reason)
            audit(state,task=str(task),shop=shop,reason=reason)

    def need_evidence(self,ledger,job,reason):
        self.end_attempt(ledger,job,"NEEDS_EVIDENCE",reason)
        audit("NEEDS_EVIDENCE",task=str(job["task_id"]),shop=job["shop_id"],reason=reason)

    def financial_proof(self,body,record,ledger,receipt,shop):
        admitted=record["binding"]
        current=receipt["taskId"]
        source_rows=ledger.execute(f"""SELECT dataset_hash, source_payload->'manifest' AS manifest FROM {SOURCE}
            WHERE task_id=%s AND run_id=%s AND actor_id=%s AND scope='SYNTHETIC_ONLY'""",
            (current,receipt["runId"],record["actor"])).fetchall()
        require(all(row["dataset_hash"]==row["manifest"]["datasetHash"] for row in source_rows),
                "SOURCE_JOB_BINDING_MISMATCH")
        bundle_hash=bundle(current,receipt["runId"],receipt["datasetHash"],[row["manifest"] for row in source_rows])
        require(bundle_hash==admitted["financialEvidenceBundleHash"],"FINANCIAL_BUNDLE_HASH_MISMATCH")
        bound={key:receipt[key] for key in ("taskId","runId","generationId","fence","datasetHash")}
        bound.update(shopIds=admitted["shops"],financialEvidenceContract=admitted["financialEvidenceContract"],
                     financialEvidenceBundleHash=bundle_hash)
        proofs=decode_extension({k:v for k,v in body.items() if k!=FINANCIAL},body[FINANCIAL],bound)
        pins={row["manifest"]["shopId"]:row["manifest"]["originalWp7DatasetHash"] for row in source_rows}
        require(all(pins[row["shopId"]]==row["originalWp7DatasetHash"] for row in proofs),"FINANCIAL_WP7_PIN_MISMATCH")
        return bundle_hash,next(r for r in proofs if r["shopId"]==str(shop))

    def publish(self,job,ledger,review,review_hash,actor):
        cfg=self.settings
        fault=self.fault
        match=str(job["task_id"])==fault.get("task") and str(job["shop_id"])==fault.get("shop")
        profile=fault.get("point") if match else None
        data={key:cfg[key] for key in ("database","writerPassword","mysql","mysqlPassword","broker","checkpointVerify")}
        data.update(jobId=str(job["job_id"]),leaseOwner=str(self.owner),ledger=ledger,reviewVersion=review,
                    reviewHash=review_hash,actor=actor,fault=profile)
        with subprocess.Popen(cfg["javaCommand"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
            proc.stdin.write(json.dumps(data).encode())
            proc.stdin.close()
            proc.stdin=None
            response=None
            for line in proc.stdout:
                if not line.startswith(b"{"): continue
                response=json.loads(line)
                if "faultBarrier" in response:
                    audit("BARRIER",point=response["faultBarrier"],task=str(job["task_id"]),shop=job["shop_id"],childPid=proc.pid)
            stderr=proc.stderr.read()
            if proc.wait(timeout=9)!=0 or response is None:
                if b"OWNER_REVOKED" in stderr:
                    raise ValueError("OWNER_REVOKED")
                if b"CONTRIBUTION_LEDGER_JOB_MISMATCH" in stderr or b"CONTRIBUTION_CHECKPOINT_INVALID" in stderr:
                    raise ValueError("PUBLISH_BINDING_MISMATCH")
                raise RuntimeError("ATOMIC_PUBLISH_UNAVAILABLE")
            audit("PUBLISHED" if "publicationId" in response else "REJECTED",task=str(job["task_id"]),shop=job["shop_id"],receipt=response,
                  run=str(job["run_id"]),generationId=str(job["generation_id"]),fenceToken=job["fence_token"],datasetHash=job["dataset_hash"],
                  lineAllocationHash=ledger["binding"].get("lineAllocationHash"),ledgerHash=ledger["ledgerHash"])

    def run(self):
        while True:
            try:
                with self.connect("ops") as listener, self.connect("ops") as reads, self.connect("ledger") as ledger:
                    listener.execute("LISTEN "+CHANNEL)
                    audit("LISTENING",owner=str(self.owner))
                    self.scan(reads,ledger)
                    last=time.monotonic()
                    while True:
                        note=next(listener.notifies(timeout=.3,stop_after=1),None)
                        if note:
                            try:
                                task=uuid.UUID(note.payload)
                            except ValueError:
                                audit("NOTIFICATION_REJECTED")
                            else:
                                self.scan(reads,ledger,task,mode="REPORT_PUBLISHED_EVENT")
                        if time.monotonic()-last>1:
                            self.scan(reads,ledger)
                            last=time.monotonic()
                        while True:
                            job=self.claim(ledger)
                            if job is None: break
                            self.process(job,reads,ledger)
            except psycopg.Error as error:
                audit("DATABASE_RETRY",error=type(error).__name__,sqlstate=error.sqlstate)
                time.sleep(.5)

if __name__=="__main__":
    Coordinator(json.load(sys.stdin)).run()
