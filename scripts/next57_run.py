"""Run one isolated merchant Task using the established WP16 bootstrap and NEXT56 services."""
import argparse
from hashlib import sha256
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import date
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
DELIVERIES = ROOT.parents[1]
WP16 = DELIVERIES / "AGENT-NEXT55-WP16" / "fence-v016-runtime"
WP53 = DELIVERIES / "AGENT-NEXT53-R1"
BASE_IMAGE = "llmall-agent-next48-worker:next48-20261126-6fa8bc51"
JAVA = "eclipse-temurin:11-jre"
ROLES = ("ops_migrator checkpoint_migrator ops_api_runtime ops_supervisor_runtime "
         "ops_recovery_runtime ops_control_operator ops_approval_issuer ops_restore_verifier "
         "ops_scope_issuer ops_tenant_reader ops_personal_api_runtime checkpoint_runtime "
         "fixture_admin postgres wp13_reader wp13_writer wp14_coordinator wp14_report_reader "
         "wp15_intake wp15_source_intake wp16_bundle_registrar checkpoint_sign checkpoint_verify plan "
         "shop trade promotion content").split()
PREFIX = "llmall.merchant-agent."
PG_URL = "jdbc:postgresql://postgres-ops:5432/next52_fixture"
ARCHIVE = Path("D:/codex/Chat/2026-11-11/referenced-chatgpt-conversation-this-is-an-2/outputs/AGENT-NEXT-21-WP17-R3-EVIDENCE.zip")


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def mount(path, target, mode="ro"):
    return f"{path.resolve().as_posix()}:{target}:{mode}"


def seed(dataset):
    tick = chr(96)
    def table(schema, name):
        return f"{tick}llmall-{schema}{tick}.{tick}{name}{tick}"
    def v(value):
        if value is None:
            return "NULL"
        if type(value) is int:
            return str(value)
        return "CONVERT(X'"+str(value).encode().hex()+"' USING utf8mb4)"
    def insert(schema, name, columns, rows):
        return f"INSERT INTO {table(schema, name)} ({columns}) VALUES " + ",".join(
            "(" + ",".join(map(v, row)) + ")" for row in rows
        ) + ";\n"
    def stamp(value):
        return value[:19].replace("T", " ") if value else None
    r = dataset["records"]
    return "".join([
        insert("shop", "shop", "id,name,type_id,images,address,x,y", (
            (row["id"], row["name"], 1, "", "NEXT57 synthetic test shop", 121, 31) for row in r["shop"])),
        insert("shop", "shop_staff", "shop_id,user_id,role",
               ((sid, actor, role) for sid in (707,708,709) for actor, role in ((5603,"OWNER"),(5602,"MANAGER")))),
        insert("item", "item", "id,shop_id,type,name,price,stock,status",
               [(570708,708,2,"NEXT57 synthetic package",6800,100,1)]),
        insert("shop","shop_stat","shop_id,stat_date,pv,uv",
               ((x["shopId"],x["statDate"],x["pv"],x["uv"]) for x in r["shop_stat"])),
        insert("trade","order","id,shop_id,order_type,total_fee,payment_type,user_id,status,create_time,pay_time",
               ((x["id"],x["shopId"],x["orderType"],x["totalFee"],x["paymentType"],x["userId"],x["status"],
                 stamp(x["createTime"]),stamp(x["payTime"])) for x in r["orders"])),
        insert("promotion","voucher","id,shop_id,title,pay_value,actual_value",
               ((x["id"],x["shopId"],x["title"],x["payValue"],x["actualValue"]) for x in r["voucher"])),
        insert("promotion","user_voucher","id,user_id,voucher_id,shop_id,status,receive_time,use_time",
               ((x["id"],x["userId"],x["voucherId"],x["shopId"],x["status"],stamp(x["receiveTime"]),stamp(x["useTime"]))
                for x in r["user_voucher"])),
    ])


def main():
    import ipaddress
    parser = argparse.ArgumentParser()
    parser.add_argument("session", type=Path)
    parser.add_argument("--subnet", type=ipaddress.IPv4Network, required=True)
    parser.add_argument("--copilot", action="store_true")
    parser.add_argument("--live-development", action="store_true")
    parser.add_argument("--approval-only", action="store_true")
    args = parser.parse_args()
    if args.live_development and not args.copilot:
        parser.error("--live-development requires --copilot")
    if args.approval_only and (not args.copilot or args.live_development):
        parser.error("--approval-only requires --copilot and a replay-only run")
    run(args.session.resolve(), args.subnet, copilot=args.copilot, live=args.live_development,
        approval_only=args.approval_only)


def run(session, subnet, *, copilot=False, live=False, approval_only=False):
    sys.path.insert(0, str(ROOT / "scripts/next56"))
    from compose_trade_fixture import manifest, PORTS
    sys.path.insert(0, str(WP16))
    from engine_control import DOCKER, EngineController, build_worker_image

    live_three = False
    if live:
        previous_calls = [event for path in session.parent.glob("*-model-mailbox/calls.json")
                          for event in json.loads(path.read_bytes())["requests"]]
        live_three = len(previous_calls) == 5
        if any(not event.get("chargeKnown") for event in previous_calls) or len(previous_calls) + (3 if live_three else 4) > 8:
            raise RuntimeError("Prior development model activity prevents another funded three-turn run")
    session.mkdir(parents=True, exist_ok=False)
    config = session / "compose.private.json"
    doc = manifest(subnet, config, "D:/develop/jdk17/bin/keytool.exe")
    svc = doc["services"]
    pw = {role: secrets.token_hex(24) for role in ROLES}
    write(session / "passwords.json", pw)
    dataset_file = DELIVERIES / "AGENT-NEXT55-WP10/WP7-DATASET-1.json"
    dataset = json.loads(dataset_file.read_bytes())
    fixture = session / "fixture"
    fixture.mkdir()
    shutil.copyfile(dataset_file, fixture / "raw.json")
    settings = json.loads((WP53 / "fixture-config.json").read_bytes())
    for name, digest in settings["sourceHashes"].items():
        raw = (WP53 / "a0-frozen-source" / name).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Frozen source digest changed")
        dest = fixture / "frozen" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
    settings.update(dataset="/fixture/raw.json", source="/tmp/next57-frozen", scratch="/replay",
                    datasetHash=dataset["meta"]["datasetHash"], marketingModelMode="REPLAY")
    write(fixture / "fixture-config.json", settings)

    def service(image, **fields):
        return dict(image=image, pull_policy="never", networks=["isolated"],
                    labels={"llmall.scope":"NEXT57_SYNTHETIC"}, **fields)

    for name, user, db in (("ops","fixture_admin","next52_fixture"), ("ledger","postgres","contribution_lab")):
        svc["postgres-"+name] = service("sha256:2cd2c0f809604aaeff6f0ec8f40aecbd025613107561015c69369a1a7f1d3416",
            environment={"POSTGRES_USER":user, "POSTGRES_DB":db, "POSTGRES_PASSWORD":pw[user]},
            volumes=[f"pg_{name}:/var/lib/postgresql/data"],
            healthcheck={"test":["CMD-SHELL","pg_isready -h 127.0.0.1 -U $$POSTGRES_USER -d $$POSTGRES_DB"],
                         "interval":"2s", "retries":40})
        doc["volumes"]["pg_"+name] = {}
    packages = "python_deps:/opt/venv/lib/python3.14/site-packages:ro"
    doc["volumes"]["python_deps"] = {}
    svc["init-python"] = service(BASE_IMAGE, profiles=["setup"], user="0:0",
        entrypoint=["/opt/venv/bin/python","-B","/runtime/init_python.py"],
        volumes=[mount(WP16/"init_python.py","/runtime/init_python.py"), mount(WP16/"wheel-lock.json","/runtime/wheel-lock.json"),
                 mount(WP16.parent/"fence-runtime/wheels","/wheels"), "python_deps:/offline-venv-packages"])
    svc["init-pg"] = service(BASE_IMAGE, profiles=["setup"],
        entrypoint=["/opt/venv/bin/python","-B","/runtime/init_db.py"],
        volumes=[packages, mount(WP16/"init_db.py","/runtime/init_db.py"), mount(session/"passwords.json","/runtime/passwords.json"),
                 mount(WP16/"session/bootstrap","/bootstrap"), mount(WP16/"session/ops-migrations","/migrations/ops"),
                 mount(ROOT/"sql/agent/merchant-lifecycle","/migrations/lifecycle"),
                 mount(ROOT/"sql/agent/merchant-contribution","/migrations/contribution")])
    (session/"seed.sql").write_text(seed(dataset), encoding="utf8")
    svc["db"]["volumes"] += [
        mount(ROOT/"sql/merged/30-content.sql","/docker-entrypoint-initdb.d/90-content.sql"),
        mount(ROOT/"sql/merged/06-content-message-log.sql","/docker-entrypoint-initdb.d/91-content-outbox.sql"),
        mount(session/"seed.sql","/docker-entrypoint-initdb.d/zz-next57.sql")]
    svc["db"]["networks"] = {"isolated":{"aliases":["mysql-fixture"]}}
    content = json.loads(json.dumps(svc["trade"]))
    content["volumes"][0] = mount(ROOT/"llmall-content-service/target/llmall-content-service.jar","/fixture.jar")
    svc["content"] = content
    domain_ports = {**PORTS, "content":8080, "shop":8080, "trade":8080, "promotion":8080}
    topology = {f"llmall-{name}-service":[{"uri":f"http://{name}:{port}"}] for name, port in domain_ports.items()}
    for name, port in domain_ports.items():
        env = svc[name]["environment"]
        props = json.loads(env["SPRING_APPLICATION_JSON"])
        props.update({"server.port":port, "spring.cloud.discovery.client.simple.instances":topology})
        if name in ("shop","trade","promotion","content"):
            props.update({PREFIX+"tools-enabled":True,PREFIX+name+"-secret":pw[name],
                          "spring.datasource.url":f"jdbc:mysql://mysql-fixture:3306/llmall-{name}?allowPublicKeyRetrieval=true&sslMode=DISABLED&connectionTimeZone=%2B08:00"})
        if name == "shop":
            env["SPRING_PROFILES_INCLUDE"] += ",wp15-isolated"
            props.update({PREFIX+k:v for k,v in {
                "wp15-linux-isolated":True,"api-enabled":True,"marketing-enabled":True,
                "worker-docker-next48":True,
                "copilot-enabled":copilot,
                "marketing-model-mode":"REPLAY","marketing-origin":"http://broker:8100","marketing-plan-token":pw["plan"],
                "marketing-fixture-start":"2026-10-29","marketing-fixture-end":"2026-11-28",
                "marketing-fixture-reference-end":"2026-11-27","marketing-fixture-shops":"707,708,709",
                "marketing-fixture-sha256":settings["datasetHash"],"postgres-url":PG_URL,
                "personal-password":pw["ops_personal_api_runtime"],"scope-password":pw["ops_scope_issuer"],
                "reader-password":pw["ops_tenant_reader"],"next56-isolated-campaign-enabled":not approval_only,
            }.items()})
        env["SPRING_APPLICATION_JSON"] = json.dumps(props)
    gateway_props = json.loads(svc["gateway"]["environment"]["SPRING_APPLICATION_JSON"])
    gateway_props.update({PREFIX+"api-enabled":True,PREFIX+"target":"http://shop:8080"})
    svc["gateway"]["environment"]["SPRING_APPLICATION_JSON"] = json.dumps(gateway_props)

    private_broker = {"MERCHANT_CHECKPOINT_DSN":"host=postgres-ops dbname=next52_fixture user=checkpoint_runtime password="+pw["checkpoint_runtime"],
                      "MERCHANT_CHECKPOINT_SIGN":pw["checkpoint_sign"],"MERCHANT_CHECKPOINT_VERIFY":pw["checkpoint_verify"],
                      "MERCHANT_MARKETING_PLAN_TOKEN":pw["plan"],"MERCHANT_NEXT56_ISOLATED_CAMPAIGN":"true"}
    write(session/"broker.json",private_broker)
    broker_launcher = (WP16/"run_broker.sh").read_text(encoding="utf8").replace(
        "cd /agent", "cp -R /agent /tmp/next57-agent\ncp -R /fixture/frozen /tmp/next57-frozen\ncd /tmp/next57-agent"
    ).replace("access_log=False", "access_log=True")
    (session/"run-broker.sh").write_text(broker_launcher, encoding="utf8", newline="\n")
    scratch=session/"replay"
    scratch.mkdir()
    svc["broker"] = service(BASE_IMAGE, user="65532:65532",
        entrypoint=["/bin/sh","/runtime/run_broker.sh"],
        environment={"MERCHANT_MARKETING_FIXTURE_CONFIG":"/fixture/fixture-config.json","MERCHANT_MODEL_MODE":"mock",
                     "MERCHANT_COPILOT_ENABLED":"true" if copilot else "false"},
        volumes=[packages,mount(session/"run-broker.sh","/runtime/run_broker.sh"),mount(session/"broker.json","/runtime/broker.json"),
                 mount(ROOT/"llmall-ai-agent/merchant_slice","/agent"),mount(fixture,"/fixture"),
                 mount(scratch,"/replay","rw"),mount(ARCHIVE,"/frozen-adapter.zip")])
    model_mailbox = None
    if live:
        model_mailbox = session.with_name(session.name+"-model-mailbox")
        model_mailbox.mkdir()
        svc["broker"]["environment"]["MERCHANT_COPILOT_DEVELOPMENT_MODEL"] = "mailbox-three" if live_three else "mailbox"
        svc["broker"]["volumes"].append(mount(model_mailbox,"/live-model","rw"))
    rid = "next50-"+date.today().strftime("%Y%m%d")+"-"+secrets.token_hex(4)
    project = "next55wp16-fence-"+("r1-" if copilot else "next57-")+rid[-8:]
    image = build_worker_image(ROOT, rid)
    engine = EngineController(session/"engine",session/"workers",rid,project,image)
    java_runtime = session/"java"
    with ZipFile(ROOT/"llmall-shop-service/target/llmall-shop-service.jar") as archive:
        archive.extractall(java_runtime, [name for name in archive.namelist()
                            if name.startswith(("BOOT-INF/classes/", "BOOT-INF/lib/"))])
    for role in ("supervisor","recovery"):
        props={"spring.profiles.active":"wp15-isolated",PREFIX+"wp15-linux-isolated":True,
               PREFIX+"postgres-url":PG_URL,PREFIX+"checkpoint-origin":"http://broker:8100"}
        if role=="supervisor":
            props.update({PREFIX+"checkpoint-sign":pw["checkpoint_sign"],
                          PREFIX+"supervisor-password":pw["ops_supervisor_runtime"]})
            for domain in ("shop","trade","promotion","content"):
                props.update({PREFIX+domain+"-origin":f"http://{domain}:8080",PREFIX+domain+"-secret":pw[domain]})
        else:
            props.update({PREFIX+"checkpoint-verify":pw["checkpoint_verify"],
                          PREFIX+"recovery-password":pw["ops_recovery_runtime"]})
        write(session/f"{role}.json",props)
        svc[role] = service(JAVA, environment={"WP15_WORKER_IMAGE":image,"WP15_WORKER_RUN":rid},
            command=["java","-XX:ActiveProcessorCount=2","-Xmx128m",
                     "-cp","/java/BOOT-INF/classes:/java/BOOT-INF/lib/*",
                     "com.llmall.shop.merchant.Wp15LinuxExecution",role],
            volumes=[mount(java_runtime,"/java"),
                     mount(session/f"{role}.json","/runtime/service.json"),mount(session/"engine","/engine","rw")])
    svc["probe"] = service(BASE_IMAGE, entrypoint=["/opt/venv/bin/python","-B"],
                           volumes=[packages,mount(ROOT,"/repo"),mount(session,"/session","rw")])
    svc["frontend"] = service(BASE_IMAGE, entrypoint=["/opt/venv/bin/python","-B","/frontend.py"],
        volumes=[mount(WP16/"frontend.py","/frontend.py"),mount(ROOT/"frontend/dist","/frontend")])
    browser = DELIVERIES/"AGENT-NEXT55-WP15/browser-runtime"
    browser_program = "closeout_browser.cjs" if copilot else "next57_browser.cjs"
    launcher = (browser/"run.sh").read_text(encoding="utf8")
    launcher = launcher.replace('exec /tmp/chrome/node /browser/six-shops.cjs',
                                '/opt/venv/bin/python -B /session/browser-frontend.py &\n'
                                f'exec /tmp/chrome/node /runner/{browser_program} "$1"')
    (session/"run-browser.sh").write_text(launcher, encoding="utf8", newline="\n")
    local_frontend = (WP16/"frontend.py").read_text(encoding="utf8").replace('("0.0.0.0",8080)', '("127.0.0.1",8080)')
    (session/"browser-frontend.py").write_text(local_frontend, encoding="utf8")
    svc["browser"] = service(BASE_IMAGE, profiles=["browser"], user="65532:65532",
        read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges:true"], shm_size="128m",
        tmpfs=["/tmp:rw,exec,nosuid,nodev,size=384m"], entrypoint=["/bin/sh","/session/run-browser.sh"],
        volumes=[mount(browser,"/browser"),mount(browser.parent/"browser-assets","/assets"),
                 mount(ROOT/"scripts","/runner"),mount(session,"/session","rw"),mount(ROOT/"frontend/dist","/frontend")])
    write(config,doc)
    compose=[*DOCKER,"compose","-p",project,"-f",str(config)]
    tag="llmall-next55-wp16-fence-worker:"+rid
    def execute(*cmd, **kwargs):
        subprocess.run([*compose,*cmd],check=True,timeout=200,**kwargs)

    def capture(*cmd):
        return subprocess.check_output([*compose,*cmd],text=True,timeout=20).strip()

    replacement = []

    def replace_graph_worker(expected_stage):
        old = capture("ps","-q","broker")
        if not old:
            raise RuntimeError("Missing running Graph worker")
        execute("kill","--signal","SIGKILL","broker")
        exit_code = subprocess.check_output([*DOCKER,"inspect","--format","{{.State.ExitCode}}",old],
                                            text=True,timeout=10).strip()
        if exit_code != "137":
            raise RuntimeError("Forced Graph worker termination not verified")
        execute("rm","-f","broker")
        execute("up","-d","--no-deps","broker")
        new = capture("ps","-q","broker")
        if not new or old == new:
            raise RuntimeError("Independent replacement Graph worker not verified")
        replacement.append({"at":expected_stage,"oldContainer":old,"oldExitCode":137,"newContainer":new})
        write(session/"GRAPH-WORKER-REPLACEMENTS.json", replacement)
        execute("run","--rm","--no-deps","-T","probe","/repo/scripts/next57_probe.py","--ready")
    business_completed = False
    adapter = None
    try:
        engine.start()
        execute("up","-d","--wait","db","redis","mq","nacos","postgres-ops","postgres-ledger")
        execute("run","--rm","--no-deps","-T","init-python")
        execute("run","--rm","--no-deps","-T","init-pg")
        execute("run","--rm","--no-deps","-T","probe","/repo/scripts/next57_register.py")
        execute("up","-d","gateway","shop","user","trade","pay","item","promotion","content","broker","supervisor","recovery","frontend")
        execute("run","--rm","--no-deps","-T","probe","/repo/scripts/next57_probe.py","--ready")
        if live:
            import time
            subprocess.run([*DOCKER,"info","--format","{{.OSType}}/{{.Architecture}}"],
                           check=True,timeout=20,stdout=subprocess.DEVNULL)
            with (session/"live-adapter.log").open("wb") as adapter_log:
                arguments = ["D:/dsh/llmall/llmall-ai-agent/.venv/Scripts/python.exe","-B",
                    str(ROOT/"scripts/next57_live_adapter.py"),"--spool",str(model_mailbox)]
                if live_three:
                    arguments.append("--skip-analysis")
                adapter = subprocess.Popen(arguments,
                    stdout=adapter_log,stderr=subprocess.STDOUT)
            for _ in range(150):
                if (model_mailbox/"READY").is_file():
                    break
                if adapter.poll() is not None:
                    raise RuntimeError("Development Adapter preflight failed locally")
                time.sleep(.1)
            else:
                raise RuntimeError("Development Adapter readiness unavailable")
            execute("run","--rm","--no-deps","-T","browser","live-create")
            execute("run","--rm","--no-deps","-T","probe","/repo/scripts/closeout_probe.py","seal")
            execute("run","--rm","--no-deps","-T","browser","live-verify-three" if live_three else "live-verify")
        elif copilot:
            execute("run","--rm","--no-deps","-T","browser","create")
            execute("run","--rm","--no-deps","-T","probe","/repo/scripts/closeout_probe.py","seal")
            execute("run","--rm","--no-deps","-T","browser","confirm")
            interrupt = json.loads((session/"BROWSER-INTERRUPT.json").read_bytes())
            if interrupt["stage"] != "OWNER_APPROVAL_INTERRUPT":
                raise RuntimeError("Original Graph did not reach OWNER approval interrupt")
            if approval_only:
                execute("run","--rm","--no-deps","-T","browser","approve-only")
                execute("run","--rm","--no-deps","-T","probe","/repo/scripts/closeout_probe.py","revoke")
            else:
                replace_graph_worker("OWNER_APPROVAL_INTERRUPT")
                execute("run","--rm","--no-deps","-T","browser","approve")
                replace_graph_worker("REVALIDATE")
                execute("run","--rm","--no-deps","-T","probe","/repo/scripts/closeout_probe.py","revoke")
                execute("run","--rm","--no-deps","-T","browser","resume")
                execute("run","--rm","--no-deps","-T","probe","/repo/scripts/closeout_probe.py","trade")
        else:
            execute("run","--rm","--no-deps","-T","browser","create")
            execute("run","--rm","--no-deps","-T","probe","/repo/scripts/next57_probe.py")
        if not live and not approval_only:
            execute("run","--rm","--no-deps","-T","browser","review")
        business_completed = True
    finally:
        cleanup_errors = []

        def cleanup(label, operation):
            try:
                operation()
            except Exception as error:
                cleanup_errors.append({"action":label,"errorType":type(error).__name__})

        if adapter is not None:
            def stop_adapter():
                if adapter.poll() is None:
                    adapter.terminate()
                    adapter.wait(timeout=10)
                if (model_mailbox/"calls.json").is_file():
                    shutil.copyfile(model_mailbox/"calls.json", session/"MODEL-CALL-RECORDS.json")
            cleanup("development-adapter", stop_adapter)
        cleanup("worker-engine", engine.close)
        with (session/"services.log").open("wb") as log:
            cleanup("service-logs", lambda: subprocess.run([*compose,"logs","--no-color","--tail","120"],
                    stdout=log,stderr=subprocess.STDOUT,timeout=35,check=True))
        cleanup("compose", lambda: execute("--profile","*","down","-v","--remove-orphans","--timeout","4"))
        cleanup("worker-image", lambda: subprocess.run([*DOCKER,"image","rm",tag],timeout=20,check=True))
        inventory = {}
        for field, args, label in (
            ("remainingContainers", ["ps","-aq"], f"com.docker.compose.project={project}"),
            ("remainingWorkers", ["ps","-aq"], f"llmall.wp15-project={project}"),
            ("remainingNetworks", ["network","ls","-q"], f"com.docker.compose.project={project}"),
            ("remainingVolumes", ["volume","ls","-q"], f"com.docker.compose.project={project}"),
        ):
            cleanup(field, lambda: inventory.update({field:subprocess.check_output(
                [*DOCKER,*args,"--filter","label="+label], text=True,timeout=12).split()}))
        complete = len(inventory)==4 and not any(inventory.values()) and not cleanup_errors
        write(session/"resource-audit.json", {"project":project,"workerRun":rid,"cleanupCompleted":complete,
                    "businessCompleted":business_completed,
                    "cleanupErrors":cleanup_errors,**inventory})
        if not complete:
            raise RuntimeError("NEXT57 cleanup requires attention")


if __name__ == "__main__":
    main()
