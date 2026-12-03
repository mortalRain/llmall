"""Bring up only NEXT49-owned PostgreSQL and route synthetic evidence through the real Java/Broker stack."""
import argparse
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
import traceback
from uuid import uuid4, uuid7


def port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("historical_fixture", type=Path)
    parser.add_argument("verified_broker_deps", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("run")
    parser.add_argument("image")
    parser.add_argument("--point", choices=[f"C{i}" for i in range(1, 13)])
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--business", choices=["B1","B4","B5"])
    parser.add_argument("--late-terminal", action="store_true")
    parser.add_argument("--concurrent", action="store_true")
    parser.add_argument("--conflict", choices=["wrong-image","duplicate"])
    parser.add_argument("--stop-injection", action="store_true")
    args = parser.parse_args()
    if args.samples != 30:
        parser.error("NEXT50 performance requires exactly 30 tasks")
    if not re.fullmatch(r"next50-[0-9]{8}-[0-9a-f]{8}", args.run) or not re.fullmatch(r"sha256:[a-f0-9]{64}", args.image):
        raise ValueError("unexpected synthetic run identity")
    repo = Path(__file__).resolve().parents[3]
    args.output.mkdir(exist_ok=False)
    sys.path[:0] = [str(args.historical_fixture), str(args.verified_broker_deps)]
    import run38 as former
    from run38 import v, iso, cases
    import xml.etree.ElementTree as ET
    module = repo / "llmall-shop-service/target"
    manifest = module / "surefire-reports/TEST-com.llmall.shop.merchant.DockerWorkerFrameTest.xml"
    properties = ET.parse(manifest).getroot().find("properties")
    classpath = next(item.attrib["value"] for item in properties if item.attrib["name"] == "java.class.path")
    assert str(module / "classes").replace("\\", "/").lower() in classpath.replace("\\", "/").lower()
    assert (module / "test-classes/com/llmall/shop/merchant/DockerWorkerIntegrationTest.class").is_file()
    import httpx

    docker = Path("D:/Docker/resources/bin/docker.exe")
    compose = docker.with_name("docker-compose.exe")
    cli = [str(docker), "--context", "desktop-linux"]
    digest = sha256(docker.read_bytes()).hexdigest()
    assert digest == "6c699720bb9523dedb9eb5d22a49951ea9210dbdb1314a3554029eee9be76896"
    assert subprocess.check_output(cli + ["info", "--format", "{{.ID}}|{{.OSType}}"], encoding="utf8").strip() == (
        "64e12014-ba14-475a-b69c-35812e2579a1|linux")
    former.V004 = repo / "sql/agent/merchant/V004__personal_merchant_tasks.sql"
    v.CANDIDATE = args.output
    labels = {"project": "llmall-agent", "stage": "next50", "environment": "synthetic", "run-id": args.run}
    report = {"run": args.run, "fixture": "SYNTHETIC", "milestones": [], "realModelRequests": 0}
    iso.PORT = port()
    broker_port = port()
    while broker_port == iso.PORT:
        broker_port = port()

    def local_engine(argv, *, env=None, data=None, timeout=1200):
        if argv[:4] == ["docker", "context", "inspect", "desktop-linux"]:
            return subprocess.check_output([str(docker), *argv[1:]], env=env, timeout=10)
        if argv[:3] != ["docker", "--context", "desktop-linux"]:
            raise ValueError("unexpected historical Docker invocation")
        config = dict(env or {})
        params = argv[3:]
        if params[0] == "compose":
            config["DOCKER_CONTEXT"] = "desktop-linux"
            actual = [str(compose), *params[1:]]
        else:
            if params[:2] == ["run", "--rm"]:
                params[2:2] = [part for key, value in labels.items() for part in ("--label", f"{key}={value}")]
            actual = cli + params
        proc = subprocess.run(actual, env=config, input=data, capture_output=True, timeout=timeout, cwd=args.output)
        if proc.returncode:
            text = v.sanitize(proc.stderr.decode("utf8", "replace"))
            report["milestones"].append({"dockerAction": params[0], "exit": proc.returncode, "error": text[-1600:]})
            raise iso.IsolationError("NEXT49 isolated Docker operation failed")
        return proc.stdout

    iso.shell = local_engine

    class Fixture(former.Fixture):
        def compose(self, *params):
            if params == ("up", "-d", "postgres"):
                spec = json.loads(self.compose_path.read_bytes())
                spec["services"]["postgres"].update(labels=labels, pull_policy="never")
                spec["volumes"]["pgdata"]["labels"] = labels
                raw_routes = subprocess.check_output([
                    "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-Command",
                    "Get-NetRoute -AddressFamily IPv4 | Select-Object -ExpandProperty DestinationPrefix"
                ], encoding="ascii")
                routes = [ipaddress.ip_network(row.strip()) for row in raw_routes.splitlines()
                          if row.strip() and row.strip() != "0.0.0.0/0"]
                network_ids = self.docker("network", "ls", "-q").decode().split()
                configs = self.docker("network", "inspect", "--format", "{{json .IPAM.Config}}", *network_ids).decode().splitlines()
                routes.extend(ipaddress.ip_network(net["Subnet"]) for line in configs for net in json.loads(line) or []
                              if net.get("Subnet") and ":" not in net["Subnet"])
                blocks = list(ipaddress.ip_network("198.18.224.0/19").subnets(new_prefix=28))
                offset = int.from_bytes(sha256(args.run.encode()).digest()[:2]) % len(blocks)
                subnet = next(str(block) for block in blocks[offset:] + blocks[:offset]
                              if all(not block.overlaps(existing) for existing in routes))
                spec["networks"] = {"default": {"labels": labels, "ipam": {"config": [{"subnet": subnet}]}}}
                self.compose_path.write_text(json.dumps(spec), encoding="utf8")
                return super(former.Fixture, self).compose(*params)
            return super().compose(*params)

    db = Fixture()
    db.project = "llmall-agent-" + args.run + "-pg"
    db.work = args.output / db.project
    db.env_file = db.work / "empty.env"
    db.compose_path = db.work / "compose.json"
    db.passwords.update({key: secrets.token_hex(32) for key in ("checkpoint_runtime", "checkpoint_write", "checkpoint_verify")})
    v.db = db
    v.runtime = cases
    report.update(project=db.project, postgresPort=iso.PORT, brokerPort=broker_port)
    broker = None
    holding_attach = None

    def start_broker():
        broker_env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
        broker_env.update(PYTHONPATH=str(args.verified_broker_deps),
                          MERCHANT_CHECKPOINT_DSN=cases.psycopg.conninfo.make_conninfo(**db.conninfo("checkpoint_runtime")),
                          MERCHANT_CHECKPOINT_SIGN=db.passwords["checkpoint_write"],
                          MERCHANT_CHECKPOINT_VERIFY=db.passwords["checkpoint_verify"])
        child = subprocess.Popen([sys.executable, "-B", "-u", str(repo / "llmall-ai-agent/merchant_slice/checkpoint_broker.py"),
                                  str(broker_port)], env=broker_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            if child.poll() is not None:
                raise RuntimeError(f"Broker failed to start, exit={child.returncode}")
            with socket.socket() as probe:
                probe.settimeout(0.3)
                if probe.connect_ex(("127.0.0.1", broker_port)) == 0:
                    return child
            time.sleep(0.2)
        child.kill()
        child.wait(timeout=5)
        raise TimeoutError("Broker listener")

    try:
        for image in (iso.PG_IMAGE, iso.FLYWAY_IMAGE):
            meta = db.docker("image", "inspect", "--format", "{{json .RepoDigests}}", image).decode()
            assert image.split("@")[1] in meta
        db.start()
        db.migrate()
        db.migrate_v002()
        db.migrate_v003()
        db.migrate_v004()
        migration = repo / "sql/agent/merchant/V005__docker_worker_reconciliation.sql"
        folder = db.work / "migrations"
        (folder / migration.name).write_bytes(migration.read_bytes())
        next_migration = migration.with_name("V006__docker_worker_lifecycle.sql")
        (folder / next_migration.name).write_bytes(next_migration.read_bytes())
        v7 = migration.with_name("V007__docker_controlled_terminalization.sql")
        (folder / v7.name).write_bytes(v7.read_bytes())
        flyway = ("run", "--rm", "--pull", "never", "--platform", "linux/amd64", "--network", f"{db.project}_default",
                  "--env", "FLYWAY_PASSWORD", "--mount", f"type=bind,source={folder},target=/flyway/sql,readonly",
                  iso.FLYWAY_IMAGE, f"-url=jdbc:postgresql://postgres:5432/{iso.DB_MAIN}", "-user=ops_migrator",
                  "-defaultSchema=ops", "-schemas=ops", "-createSchemas=false", "-cleanDisabled=true",
                  "-baselineOnMigrate=false", "-outOfOrder=false", "-locations=filesystem:/flyway/sql")
        for action in ("migrate", "validate"):
            db.docker(*flyway, action, env={**db.env, "FLYWAY_PASSWORD": db.passwords["ops_migrator"]})
        with db.connect("ops_owner", dict_rows=True) as reader:
            report["flyway"] = reader.execute("SELECT version,script,checksum,success FROM ops.flyway_schema_history "
                                              "WHERE version IS NOT NULL ORDER BY installed_rank").fetchall()
            assert [item["version"] for item in report["flyway"]] == ["001", "002", "003", "004", "005", "006", "007"]
            assert all(item["success"] for item in report["flyway"])
        report["postgresContainer"] = db.container
        # Prove the migration role can roll back a failed extension without removing V006 from the ledger.
        with db.connect("ops_owner") as owner:
            try:
                with owner.transaction():
                    owner.execute("CREATE TABLE ops.next49_migration_rollback_probe (id integer PRIMARY KEY)")
                    owner.execute("SELECT 1/0")
            except cases.psycopg.Error as rolled_back:
                assert rolled_back.sqlstate == "22012"
            else:
                raise AssertionError("rollback fault did not fire")
            assert owner.execute("SELECT to_regclass('ops.next49_migration_rollback_probe') IS NULL").fetchone()[0]
            assert owner.execute("SELECT success FROM ops.flyway_schema_history WHERE version='006'").fetchone()[0]
        with db.connect(former.API) as api:
            try:
                api.execute("SELECT * FROM ops.ops_docker_worker")
            except cases.psycopg.Error as denied:
                assert denied.sqlstate == "42501"
            else:
                raise AssertionError("public API role can read the private lifecycle ledger")
        report["migrationRollbackProbe"] = "FAILED_DDL_TRANSACTION_ROLLED_BACK_V006_RETAINED"
        report["apiLedgerAccess"] = "42501"
        iso.ROLES = (*former.earlier.OLD_ROLES, *former.earlier.UPDATE_ROLES, former.API)
        cases.checkpointer_schema(db)
        cases.restore_attestation_smoke(db)
        report["milestones"].append("POSTGRES_AND_CHECKPOINT_INITIALIZED")
        broker = start_broker()

        task, run = uuid7(), uuid7()
        today = datetime.now(timezone(timedelta(hours=8))).date()
        binding = {"question": "分析最近七天三家门店经营概况", "start": str(today - timedelta(days=7)), "end": str(today)}
        body = json.dumps(binding, ensure_ascii=False, separators=(",", ":")).encode()
        fingerprint = sha256(body).digest()
        if not args.business:
            with db.connect(former.API) as api:
                assert task == cases.invoke(api, "admit_personal_task", 18, task, run, uuid7(), fingerprint, body,
                                        cases.AUTHORIZATION, fingerprint, cases.Jsonb(binding), [101, 202, 303], cases.expiry(3))
        batch = [(task, run)]
        if not args.point and not args.business:
            with db.connect(former.API) as api:
                for _ in range(args.samples - 1):
                    item_task, item_run = uuid7(), uuid7()
                    assert item_task == cases.invoke(api, "admit_personal_task", 18, item_task, item_run, uuid7(),
                                                     fingerprint, body, cases.AUTHORIZATION, fingerprint, cases.Jsonb(binding),
                                                     [101, 202, 303], cases.expiry(5))
                    batch.append((item_task, item_run))
        options = {"JDBC": f"jdbc:postgresql://127.0.0.1:{iso.PORT}/{iso.DB_MAIN}",
                   "SUP": db.passwords["ops_supervisor_runtime"], "REC": db.passwords["ops_recovery_runtime"],
                   "SIGN": db.passwords["checkpoint_write"], "VERIFY": db.passwords["checkpoint_verify"],
                   "AUDIT": db.passwords["ag30_admin"], "BROKER": f"http://127.0.0.1:{broker_port}",
                   "TASK": str(task), "IMAGE": args.image, "RUN": args.run, "INTEGRATION": "1"}
        java_env = {**db.env, "JAVA_HOME": "D:/develop/jdk11", **{"AG48_" + key: value for key, value in options.items()}}
        if not args.point and not args.business:
            java_env["AG48_TASKS"] = ",".join(str(item[0]) for item in batch)
        def java(method, environment, logfile):
            mode = "recover" if method == "recoverUntilSettled" else "execute"
            command = ["D:/develop/jdk11/bin/java.exe", "-cp", classpath,
                       "com.llmall.shop.merchant.DockerWorkerIntegrationTest", mode]
            completed = subprocess.run(command, env=environment, cwd=repo, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, timeout=245)
            output = "\n".join(v.sanitize(completed.stdout.decode("utf8", "replace")).splitlines()) + "\n"
            (args.output / logfile).write_text(output, encoding="utf8")
            return completed, output

        def snapshot():
            with db.connect("ops_owner", dict_rows=True) as owner:
                data = owner.execute("SELECT t.state, g.generation_id, g.consumed_at IS NOT NULL AS consumed, "
                                     "d.state AS lifecycle, d.last_result, d.container_id, "
                                     "(SELECT count(*) FROM ops.ops_task_result WHERE task_id=t.task_id) AS published, "
                                     "(SELECT count(*) FROM ops.ops_attempt_generation WHERE attempt_id=a.attempt_id) AS generations "
                                     "FROM ops.ops_task t JOIN ops.ops_attempt a ON a.task_id=t.task_id "
                                     "JOIN ops.ops_attempt_generation g ON g.attempt_id=a.attempt_id "
                                     "LEFT JOIN ops.ops_docker_worker d ON d.generation_id=g.generation_id "
                                     "WHERE t.task_id=%s", (task,)).fetchone()
            with db.connect("checkpoint_runtime") as checkpoint:
                count = checkpoint.execute("SELECT count(*) FROM checkpoint.checkpoints WHERE thread_id=%s", (str(run),)).fetchone()[0]
            names = db.docker("ps", "-a", "--no-trunc", "--filter", f"label=run-id={args.run}",
                              "--filter", "label=generation", "--format", "{{.ID}} {{.State}}").decode().splitlines()
            return {"ledger": data, "engine": names, "checkpointRows": count}

        def reconcile_view(target, generation):
            with db.connect("ops_recovery_runtime") as reader:
                return cases.invoke(reader, "read_docker_reconciliation", target, generation)

        def must_refuse(action, codes=("55000",)):
            try:
                action()
            except cases.psycopg.Error as error:
                assert error.sqlstate in codes, error.sqlstate
                return error.sqlstate
            raise AssertionError("unsafe terminalization allowed")

        def late_create_and_terminal(initial, generation, restore_env):
            assert initial["resource"] == "CREATE_INTENT" and initial["containerId"] is None
            name = f"llmall-agent-{args.run}-{generation}"
            from check_isolation import FLAGS
            extras = [item for key,val in {**labels,"generation":str(generation)}.items()
                      for item in ("--label",f"{key}={val}")]
            container = db.docker("create","--name",name,*extras,*FLAGS,"--interactive",args.image).decode().strip()
            assert re.fullmatch("[a-f0-9]{64}",container)
            interrupted, log = java("recoverUntilSettled",dict(restore_env,AG49_POINT="R4"),"RECOVERY-ADOPT-HALT.log")
            assert interrupted.returncode == 49 and "AG49_HALT R4 " in log
            after_halt = reconcile_view(task,generation)
            assert after_halt["containerId"] is None and after_halt["holdsSlot"]
            done,log=java("recoverUntilSettled",restore_env,"RECOVERY-LATE.log")
            assert done.returncode==0 and "AG49_RECOVERY_PASS" in log
            ready = reconcile_view(task,generation)
            assert ready["containerId"]==container and ready["resource"]=="CLEANED" and ready["result"]=="UNKNOWN"
            assert ready["proof"] and ready["approvalCommand"] and ready["holdsSlot"] and not ready["consumed"]
            approval = sha256(uuid4().bytes).digest()
            params=(ready["controlEpoch"],ready["generationEpoch"],task,generation,ready["fence"],ready["version"],approval)
            query="SELECT ops.terminalize_docker_unstarted(%s,%s,%s,%s,%s,%s,%s::ops.sha256)"
            with db.connect("ops_approval_issuer") as issuer:
                issuer.execute("SELECT ops.register_approval('DOCKER_TERMINALIZE_UNSTARTED',%s::ops.sha256,%s,%s,%s)",
                               (approval,cases.Jsonb(ready["approvalCommand"]),uuid4(),cases.expiry(2)))
            with db.connect("ops_recovery_runtime") as rec:
                wrong_epoch=must_refuse(lambda:rec.execute(query,(uuid4(),*params[1:])))
                wrong_fence=must_refuse(lambda:rec.execute(query,(*params[:4],ready["fence"]+1,*params[5:])))
                wrong_task=must_refuse(lambda:rec.execute(query,(*params[:2],uuid4(),*params[3:])))
                wrong_approval=must_refuse(lambda:rec.execute(query,(*params[:-1],sha256(b"wrong").digest())))
                # Legacy direct calls cannot turn a digest into terminal permission. Roll back the proof-close as well.
                proof=bytes.fromhex(ready["proof"])
                try:
                    with rec.transaction():
                        rec.execute("SELECT ops.close_unconsumed(%s,%s,%s,%s,%s,%s::ops.sha256)",
                                    (params[0],params[1],task,generation,params[4],proof))
                        rec.execute("SELECT ops.terminalize_attempt(%s,%s,%s,%s,%s,%s,'FAILED','TEST','NOT_CONSUMED',"
                                    "%s::ops.sha256,%s::ops.sha256,%s::ops.sha256,%s::ops.sha256,%s::ops.sha256,%s::ops.sha256)",
                                    (params[0],params[1],task,params[5],generation,params[4],*(proof,)*6))
                except cases.psycopg.Error as error:
                    assert error.sqlstate=="55000"
                else:
                    raise AssertionError("legacy RPC bypassed approval")
            with db.connect(former.API) as api:
                wrong_role=must_refuse(lambda:api.execute(query,params),("42501",))
            worker_env={**os.environ,"AG50_FIXTURE_DSN":db.conninfo("ops_recovery_runtime")["host"],
                        "AG50_FIXTURE_PASSWORD":db.passwords["ops_recovery_runtime"],
                        "AG50_FIXTURE_ARGS":json.dumps([str(v) if i<4 else (v.hex() if i==6 else v) for i,v in enumerate(params)]),
                        "AG50_FIXTURE_PORT":str(iso.PORT),"AG50_FIXTURE_DB":iso.DB_MAIN,
                        "AG50_FIXTURE_GO":str(args.output/"terminal-go"),
                        "PYTHONPATH":str(args.verified_broker_deps)}
            child_code = """import json,os,time,psycopg
from pathlib import Path
a=json.loads(os.environ['AG50_FIXTURE_ARGS'])
with psycopg.connect(host='127.0.0.1',port=os.environ['AG50_FIXTURE_PORT'],dbname=os.environ['AG50_FIXTURE_DB'],user='ops_recovery_runtime',password=os.environ['AG50_FIXTURE_PASSWORD'],autocommit=True) as c:
 print('READY',os.getpid(),flush=True)
 deadline=time.monotonic()+8
 while not Path(os.environ['AG50_FIXTURE_GO']).exists():
  if time.monotonic()>deadline: raise TimeoutError()
  time.sleep(.02)
 try:
  c.execute('SELECT ops.terminalize_docker_unstarted(%s,%s,%s,%s,%s,%s,%s::ops.sha256)',(*a[:-1],bytes.fromhex(a[-1])))
  print('COMMITTED')
 except psycopg.Error as e: print(e.sqlstate)
"""
            children = [subprocess.Popen([sys.executable,"-B","-c",child_code],env=worker_env,stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE,text=True,encoding="utf8") for _ in range(2)]
            try:
                identities=[child.stdout.readline().strip() for child in children]
                assert all(re.fullmatch(r"READY \d+",row) for row in identities)
                assert identities[0]!=identities[1]
                (args.output/"terminal-go").touch(exist_ok=False)
                votes=[child.communicate(timeout=12)[0].strip() for child in children]
            finally:
                for child in children:
                    if child.poll() is None: child.kill(); child.wait(timeout=5)
            assert sorted(votes)==["55000","COMMITTED"]
            with db.connect("ops_recovery_runtime") as rec:
                replay=must_refuse(lambda:rec.execute(query,params))
            old = reconcile_view(task,generation)
            assert old["result"]=="FAILED" and not old["holdsSlot"] and not old["consumed"]
            with db.connect("ops_owner") as audit:
                assert audit.execute("SELECT count(*) FROM ops.ops_action_approval WHERE approval_hash=%s AND consumed_at IS NOT NULL",
                                     (approval,)).fetchone()[0]==1
                assert audit.execute("SELECT count(*) FROM ops.ops_task_result WHERE task_id=%s",(task,)).fetchone()[0]==0
            new_task,new_run=uuid7(),uuid7()
            with db.connect(former.API) as api:
                assert new_task==cases.invoke(api,"admit_personal_task",18,new_task,new_run,uuid7(),fingerprint,body,
                                               cases.AUTHORIZATION,fingerprint,cases.Jsonb(binding),[101,202,303],cases.expiry(3))
            done,log=java("exactDockerProtocolAndRecoveryPublish",dict(java_env,AG48_TASK=str(new_task)),"NEW-TASK.log")
            assert done.returncode==0 and "AG48_INDEPENDENT_RECOVERY_PUBLISHED" in log
            with db.connect("ops_owner") as audit:
                new_state,fence=audit.execute("SELECT t.state,r.fence FROM ops.ops_task t JOIN ops.ops_task_result r USING(task_id) WHERE t.task_id=%s",(new_task,)).fetchone()
            assert new_state=="SUCCEEDED" and fence>ready["fence"]
            report["lateCreate"]={"afterSecondCrash":after_halt,"ready":ready}
            report["termination"]={"before":ready,"after":old,"concurrentIdentities":identities,"votes":votes,"replay":replay,
                                   "wrongEpoch":wrong_epoch,"wrongFence":wrong_fence,"wrongTask":wrong_task,
                                   "wrongApproval":wrong_approval,"wrongRole":wrong_role,"legacyBypass":"REJECTED"}
            report["subsequent"]={"task":str(new_task),"run":str(new_run),"state":new_state,"fence":fence,
                                  "oldTask":str(task),"oldFence":ready["fence"],"newWorkerReclaimed":True}

        def crash_scenario():
            nonlocal holding_attach
            point = args.point
            if point in ("C11", "C12"):
                done, log = java("exactDockerProtocolAndRecoveryPublish", dict(java_env, AG49_POINT="C10"), "SUPERVISOR-HALT.log")
                assert done.returncode != 0 and "AG49_HALT C10 " in log, "Supervisor did not reach Stage"
                target = "recoverUntilSettled"
                crash_env = dict(java_env, AG49_RECOVER="1", AG49_POINT=point, AG49_EXPECT="SUCCEEDED")
            else:
                target = "exactDockerProtocolAndRecoveryPublish"
                crash_env = dict(java_env, AG49_POINT=point)
            first = snapshot()
            halted, log = java(target, crash_env, "JVM-HALT.log")
            marker = re.search(r"AG49_HALT "+point+r" (\d+)", log)
            assert halted.returncode != 0 and marker, "JVM did not reach the controlled halt"
            report["crashPoint"] = point
            report["haltedJvmPid"] = int(marker[1])
            attach = re.search(r"AG49_ATTACH (\d+) (-?\d+)", log)
            if attach:
                report["attachProcess"] = {"pid": int(attach[1]), "startEpochMillis": int(attach[2])}
            report["beforeCrash"] = first
            report["afterCrash"] = snapshot()
            if args.conflict:
                assert point == "C3"
                generation = report["afterCrash"]["ledger"]["generation_id"]
                name = f"llmall-agent-{args.run}-decoy-{generation}"
                from check_isolation import FLAGS
                extras = [item for key, val in {**labels, "generation": str(generation)}.items()
                          for item in ("--label", f"{key}={val}")]
                decoy_image = args.image if args.conflict == "duplicate" else (
                    "docker.io/library/python@sha256:59f6892d5620527923071f2ae8c374f90a9208728b70ff6e72e80d75ae2dc8ff")
                if args.conflict == "wrong-image":
                    original_id = report["afterCrash"]["engine"][0].split()[0]
                    original = json.loads(db.docker("container","inspect","--format",
                                                    '[{{json .Id}},{{json .Name}},{{json .Config.Labels}},{{json .Image}},{{json .State.Status}}]',
                                                    original_id))
                    assert original[0] == original_id and original[1] == f"/llmall-agent-{args.run}-{generation}"
                    assert original[3:] == [args.image, "created"]
                    assert all(original[2].get(key) == val for key, val in {**labels, "generation": str(generation)}.items())
                    db.docker("rm",original_id)
                    name = f"llmall-agent-{args.run}-{generation}"
                decoy_id = db.docker("create","--name",name,*extras,*FLAGS,decoy_image).decode().strip()
                raw = json.loads(db.docker("container","inspect","--format",
                                           '[{{json .Id}},{{json .Config.Image}},{{json .Image}}]',decoy_id))
                assert raw[:2] == [decoy_id,decoy_image]
                report["decoy"] = {"id": decoy_id, "name": name, "image": decoy_image, "resolvedImageId": raw[2]}
                report["conflict"] = args.conflict

            expected = "SUCCEEDED" if int(point[1:]) >= 10 else ("RUNNING" if point == "C1" else "UNKNOWN")
            restore_env = dict(java_env, AG49_RECOVER="1", AG49_EXPECT=expected)
            if args.stop_injection:
                assert point == "C5" and report["afterCrash"]["ledger"]["consumed"]
                docker_id = report["afterCrash"]["ledger"]["container_id"]
                assert re.fullmatch("[a-f0-9]{64}", docker_id)
                binding = json.loads(db.docker("container", "inspect", "--format",
                                                '[{{json .Id}},{{json .Image}},{{json .Config.Labels}},{{json .State.Status}}]',
                                                docker_id))
                assert binding[:2] == [docker_id, args.image] and binding[3] == "created"
                assert all(binding[2].get(key) == value for key, value in labels.items())
                assert binding[2]["generation"] == str(report["afterCrash"]["ledger"]["generation_id"])
                # Test-only: keep stdin open on an authorized orphan without sending its task envelope.
                holding_attach = subprocess.Popen(cli + ["start", "--attach", "--interactive", docker_id],
                                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for _ in range(30):
                    state = db.docker("container", "inspect", "--format", "{{.State.Status}}", docker_id).strip()
                    if state == b"running":
                        break
                    time.sleep(.1)
                assert state == b"running"
                restore_env["AG49_INJECT"] = "stop"
                report["runningOrphan"] = {"id": docker_id, "attachPid": holding_attach.pid}
            elif args.conflict:
                restore_env["AG49_EXPECT_CONFLICT"] = "1"
            elif point in ("C2", "C3", "C4", "C7", "C12"):
                restore_env["AG49_INJECT"] = {"C2":"ps","C3":"info","C4":"inspect","C7":"ps","C12":"info"}[point]
            if args.concurrent:
                with ThreadPoolExecutor(2) as pool:
                    futures = [pool.submit(java, "recoverUntilSettled", restore_env, f"RECOVERY-{num}.log")
                               for num in (1, 2)]
                    attempts = [one.result() for one in futures]
                outputs = "".join(item[1] for item in attempts)
                pids = re.findall(r"AG49_RECOVERY_PID (\d+)", outputs)
                assert len(set(pids)) == 2 and outputs.count("AG49_REMOVE ") == 1
                report["concurrency"] = {"pids": pids, "removeCalls": 1, "published": 1}
            else:
                attempts = [java("recoverUntilSettled", restore_env, "RECOVERY.log")]
            assert all(done.returncode == 0 and "AG49_RECOVERY_PASS" in output for done, output in attempts), "Recovery did not settle"
            if attach and int(attach[2]) >= 0:
                target_pid, moment = int(attach[1]), int(attach[2])
                command = ("$p=Get-Process -Id " + str(target_pid) + " -ErrorAction SilentlyContinue; "
                           "if($p){[DateTimeOffset]::new($p.StartTime).ToUnixTimeMilliseconds()}; exit 0")
                powershell = ["C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe","-NoProfile","-Command",command]
                for _ in range(8):
                    actual = subprocess.check_output(powershell, encoding="ascii").strip()
                    if actual != str(moment):
                        break
                    time.sleep(.15)
                assert actual != str(moment), "original Docker attach process remains"
                report["attachProcess"]["originalExited"] = True
            final = snapshot()
            if point == "C8":
                assert report["afterCrash"]["checkpointRows"] == 0
            if point in ("C9", "C10", "C11", "C12"):
                assert report["afterCrash"]["checkpointRows"] > 0
            data = final["ledger"]
            assert data["state"] == expected and data["generations"] == 1 and data["published"] == (1 if expected == "SUCCEEDED" else 0)
            assert data["consumed"] == (int(point[1:]) >= 5)
            with db.connect("ops_supervisor_runtime") as sup:
                gate = cases.invoke(sup, "read_control_snapshot")
                generation = data["generation_id"]
                def denied(operation):
                    try:
                        operation()
                    except cases.psycopg.Error as error:
                        assert error.sqlstate == "55000"
                        return error.sqlstate
                    raise AssertionError("replay unexpectedly accepted")
                if expected == "UNKNOWN":
                    assert gate["slot"]["generation_id"] == str(generation)
                    report["freshClaimAfterUnknown"] = denied(lambda: sup.execute(
                        "SELECT * FROM ops.claim_next_personal_task(%s,%s,%s,%s,%s,%s,%s,%s)",
                        (gate["dispatch_epoch"], gate["activation_id"], uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), fingerprint)))
                if data["consumed"]:
                    report["permitReplay"] = denied(lambda: sup.execute("SELECT ops.consume_docker_start(%s,%s,%s)",
                        (gate["dispatch_epoch"], gate["activation_id"], generation)))
            if args.conflict:
                assert data["lifecycle"] == "QUARANTINED" and data["last_result"] == "IDENTITY_CONFLICT"
                assert any(line.split()[0] == report["decoy"]["id"] for line in final["engine"])
            else:
                assert not final["engine"], "Worker remains after recovery"
            if holding_attach is not None:
                report["runningOrphan"]["attachExit"] = holding_attach.wait(timeout=5)
            view = reconcile_view(task,generation)
            report["reconciliation"] = view
            if not view.get("approvalCommand"):
                assert view["holdsSlot"]
                with db.connect("ops_recovery_runtime") as rec:
                    report["earlyTerminationRejected"] = must_refuse(lambda: rec.execute(
                        "SELECT ops.terminalize_docker_unstarted(%s,%s,%s,%s,%s,%s,%s::ops.sha256)",
                        (view["controlEpoch"],view["generationEpoch"],task,generation,view["fence"],view["version"],sha256(b"invalid").digest())))
            if args.late_terminal:
                late_create_and_terminal(view,generation,dict(java_env,AG49_RECOVER="1",AG49_EXPECT="UNKNOWN",AG50_REQUIRE_CLEANED="1"))
            report["recovered"] = final
            report["injection"] = restore_env.get("AG49_INJECT")
            report["status"] = "PASS"

        if args.business:
            sys.path.insert(0,str(repo/"llmall-ai-agent"))
            from merchant_slice.business_golden import QUESTION,assert_gold,domain_metrics,fixture
            source=fixture(args.business,today)
            fixture_input={**source,"question":QUESTION,"idempotencyKey":str(uuid7()),
                           "toolMetrics":{shop:domain_metrics(source,shop) for shop in source["shops"]}}
            paths={"fixture":args.output/"SYNTHETIC-DATA.json","report":args.output/"PUBLISHED-REPORT.json"}
            paths["fixture"].write_text(json.dumps(fixture_input,ensure_ascii=False,indent=2),encoding="utf8")
            completed,log=java("exactDockerProtocolAndRecoveryPublish",dict(java_env,
                AG51_FIXTURE=str(paths["fixture"]),AG51_REPORT=str(paths["report"]),AG51_API=db.passwords[former.API],
                AG51_SCOPE=db.passwords["ops_scope_issuer"],AG51_READER=db.passwords["ops_tenant_reader"]),"JAVA-BUSINESS.log")
            assert completed.returncode==0 and "AG51_AUTHORIZED_READ_AND_DENIALS_VERIFIED" in log
            exported=json.loads(paths["report"].read_bytes())
            assert_gold(exported,source)
            task_id=exported["task_id"]
            with db.connect("ops_owner",dict_rows=True) as owner:
                row=owner.execute("SELECT t.state,r.run_id,r.fence,r.artifact_hash,s.checkpoint_id,d.state AS resource "
                                  "FROM ops.ops_task t JOIN ops.ops_task_result r USING(task_id) "
                                  "JOIN ops.ops_merchant_report_staging s USING(task_id) JOIN ops.ops_docker_worker d "
                                  "ON d.generation_id=r.generation_id WHERE t.task_id=%s",(task_id,)).fetchone()
                assert row["state"]=="SUCCEEDED" and row["resource"]=="CLEANED"
                assert owner.execute("SELECT count(*) AS report_count FROM ops.ops_task_result").fetchone()["report_count"]==1
            with httpx.Client(trust_env=False,timeout=5) as client:
                response=client.get(f"http://127.0.0.1:{broker_port}/checkpoint/{row['run_id']}/{row['checkpoint_id']}",
                      headers={"x-checkpoint-verify":db.passwords["checkpoint_verify"]})
                assert response.status_code==200
                checkpoint=response.json()
                assert checkpoint["report_hash"]==bytes(row["artifact_hash"]).hex() and checkpoint["task_id"]==task_id
                assert checkpoint["fence"]==row["fence"]
            assert not db.docker("ps","-aq","--filter",f"label=run-id={args.run}","--filter","label=generation").strip()
            report.update(status="PASS",scenario=args.business,exactCheckpoint=checkpoint,
                merchantController="DIRECT_CONTROLLER_REAL_ROLE_POOLS",nonOwnedAdmissionRejected=True,
                otherMerchantReadRejected=True,revokedShopReadRejected=True,createdReportCount=1,workerLeftovers=0)
        elif args.point:
            crash_scenario()
        else:
            monitor_stop=threading.Event()
            locks={"samples":0,"samplesWithLockWait":0,"maxWaiting":0,"sampleSeconds":.25}
            def observe_locks():
                try:
                    with db.connect("ag30_admin") as audit:
                        while not monitor_stop.is_set():
                            waiting=audit.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                                                  "AND application_name IN ('merchant-ops_supervisor_runtime','merchant-ops_recovery_runtime') "
                                                  "AND wait_event_type='Lock'").fetchone()[0]
                            locks["samples"]+=1
                            locks["samplesWithLockWait"]+=int(waiting>0)
                            locks["maxWaiting"]=max(locks["maxWaiting"],waiting)
                            monitor_stop.wait(.25)
                except Exception as failure:
                    locks["monitorError"]=type(failure).__name__
            load_before = db.docker("ps","-q").decode().splitlines()
            watcher=threading.Thread(target=observe_locks,daemon=True)
            watcher.start()
            try:
                completed, log = java("exactDockerProtocolAndRecoveryPublish",
                                      dict(java_env,AG50_RECOVERY_LOG=str(args.output/"PERF-RECOVERY.log")),"JAVA-E2E.log")
            finally:
                monitor_stop.set()
                watcher.join(7)
            report["databaseLocks"]=locks
            report["parallelLoad"]={"engineRunningContainersAtStart":len(load_before),"hostLogicalProcessors":os.cpu_count(),
                                    "parallelOtherNext50Fixtures":db.docker("ps","--filter","label=stage=next50","-q").decode().count("\n")-1,
                                    "historicalHostLoad":"NOT_MEASURED"}
            recover_log=(args.output/"PERF-RECOVERY.log").read_text(encoding="utf8",errors="replace")
            report["recoveryPolls"]=recover_log.count("NEXT50_RECOVERY_POLL")
            report["dockerCli"] = [{"operation":name,"microseconds":int(value)} for name,value in
                                   re.findall(r"NEXT50_DOCKER_CLI (\w+) (\d+)",log+"\n"+recover_log)]

            (args.output / "JAVA-E2E.log").write_text(log, encoding="utf8")
            assert completed.returncode == 0 and "AG48_INDEPENDENT_RECOVERY_PUBLISHED" in log
            samples = [dict(sample=int(seq), dispatchStageMs=float(dispatch), publishMs=float(whole), reclaimMs=float(clean))
                       for seq, dispatch, whole, clean in re.findall(r"^AG48_SAMPLE (\d+) ([\d.]+) ([\d.]+) ([\d.]+)$", log, re.M)]
            report["samples"] = samples
            report["attemptedSamples"] = len(re.findall(r"^AG48_SAMPLE_START \d+$", log, re.M))
            assert len(samples) == len(batch)
            report["milestones"].append("JAVA_AND_SEPARATE_RECOVERY_PUBLISHED")

            with db.connect("ops_owner", dict_rows=True) as owner:
                row = owner.execute("SELECT state FROM ops.ops_task WHERE task_id=%s", (task,)).fetchone()
                assert row["state"] == "SUCCEEDED"
                staged = owner.execute("SELECT checkpoint_id, report_hash, fence, process_identity, convert_from(report,'UTF8')::jsonb AS report FROM "
                                       "ops.ops_merchant_report_staging WHERE task_id=%s", (task,)).fetchone()
            assert staged["process_identity"].startswith("docker:")
            with httpx.Client(trust_env=False, timeout=5) as client:
                response = client.get(f"http://127.0.0.1:{broker_port}/checkpoint/{run}/{staged['checkpoint_id']}",
                                      headers={"x-checkpoint-verify": db.passwords["checkpoint_verify"]})
                assert response.status_code == 200
                value = response.json()
                assert value["run_id"] == str(run) and value["task_id"] == str(task)
                assert value["fence"] == staged["fence"] and value["report_hash"] == bytes(staged["report_hash"]).hex()
            report["exactCheckpoint"] = {**value, "checkpointId": staged["checkpoint_id"], "worker": staged["process_identity"]}
            findings = staged["report"]["findings"]
            assert [(item["shop_id"], item["kind"]) for item in findings] == [("101", "COUPON_GAP")]
            assert all(item["evidence_ids"] and item["action"] for item in findings)
            report["businessGold"] = {"couponGapShops": ["101"], "findings": len(findings),
                                      "allFindingsBoundToEvidence": True, "actionAvailable": True}
            assert report["recoveryPolls"]>0 and report["dockerCli"] and locks["samples"]>0
            with db.connect("ops_owner",dict_rows=True) as owner:
                all_rows=owner.execute("SELECT r.task_id,r.run_id,r.fence,r.artifact_hash,s.report_hash,s.checkpoint_id,"
                    "convert_from(s.report,'UTF8')::jsonb AS report,d.state AS lifecycle FROM ops.ops_task_result r "
                    "JOIN ops.ops_merchant_report_staging s USING(task_id) JOIN ops.ops_docker_worker d ON d.generation_id=r.generation_id "
                    "JOIN ops.ops_task t ON t.task_id=r.task_id WHERE t.state='SUCCEEDED' AND r.task_id=ANY(%s)",
                    ([item[0] for item in batch],)).fetchall()
            assert len(all_rows)==len(batch) and len({row["task_id"] for row in all_rows})==len(batch)
            verified=[]
            with httpx.Client(trust_env=False,timeout=5) as client:
                for row in all_rows:
                    digest=bytes(row["report_hash"]).hex()
                    assert digest==bytes(row["artifact_hash"]).hex() and row["lifecycle"]=="CLEANED"
                    val=client.get(f"http://127.0.0.1:{broker_port}/checkpoint/{row['run_id']}/{row['checkpoint_id']}",
                                   headers={"x-checkpoint-verify":db.passwords["checkpoint_verify"]})
                    assert val.status_code==200
                    val=val.json()
                    assert val["report_hash"]==digest and val["task_id"]==str(row["task_id"]) and val["fence"]==row["fence"]
                    refs={e["id"] for shop in row["report"]["shops"] for e in shop["items"]}
                    hits=row["report"]["findings"]
                    assert [(hit["shop_id"],hit["kind"]) for hit in hits]==[("101","COUPON_GAP")]
                    assert all(hit["evidence_ids"] and set(hit["evidence_ids"])<=refs for hit in hits)
                    verified.append({"task":str(row["task_id"]),"checkpointId":row["checkpoint_id"],"reportHash":digest})
            assert not db.docker("ps","-aq","--filter",f"label=run-id={args.run}","--filter","label=generation").strip()
            report["verifiedReports"]=verified
            report["workerLeftovers"]=0
            report["status"] = "PASS"
    except Exception as failure:
        report["status"] = "BLOCKED"
        report["failure"] = {"class": type(failure).__name__, "message": v.sanitize(str(failure)),
                             "sqlstate": getattr(failure, "sqlstate", None),
                             "location": traceback.extract_tb(failure.__traceback__)[-1].lineno}
    finally:
        if holding_attach is not None:
            if holding_attach.poll() is None:
                holding_attach.kill()
                holding_attach.wait(timeout=5)
            holding_attach.stdin.close()
        if broker is not None:
            broker.terminate()
            broker.wait(timeout=10)
        try:
            if db.started:
                db.compose("down", "--timeout", "5")
                volume = db.project + "_pgdata"
                for item in db.docker("volume", "ls", "-q", "--filter", f"label=run-id={args.run}").decode().split():
                    if item != volume:
                        raise RuntimeError("Unexpected NEXT49 volume")
                    actual = json.loads(db.docker("volume", "inspect", "--format", "{{json .Labels}}", item))
                    assert all(actual.get(key) == value for key, value in labels.items())
                    db.docker("volume", "rm", item)
            for item in db.docker("ps", "-aq", "--no-trunc", "--filter", f"label=run-id={args.run}").decode().split():
                facts = json.loads(db.docker("container", "inspect", "--format",
                                  '[{{json .Name}},{{json .Config.Labels}},{{json .State.Status}},{{json .Image}}]', item))
                test_decoy = report.get("decoy", {})
                expected_name = "/" + test_decoy.get("name", "")
                if item == test_decoy.get("id") and facts[0] == expected_name:
                    assert facts[3] == test_decoy["resolvedImageId"]
                else:
                    assert facts[0].startswith("/llmall-agent-" + args.run + "-") and facts[3] == args.image
                assert all(facts[1].get(key) == value for key, value in labels.items())
                if facts[2] == "running":
                    db.docker("stop", "--timeout", "2", item)
                db.docker("rm", item)
            report["cleaned"] = True
        except Exception as failure:
            report["status"] = "BLOCKED"
            report["cleanupError"] = type(failure).__name__ + ": " + v.sanitize(str(failure))
            report["cleanupErrorLine"] = traceback.extract_tb(failure.__traceback__)[-1].lineno
        (args.output / "INTEGRATION-RESULT.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf8")
    print(report["status"], report.get("failure"), report.get("cleanupError"))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
