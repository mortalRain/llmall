"""Exercise the NEXT48 runtime profile with synthetic data and no external target."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

DOCKER = Path("D:/Docker/resources/bin/docker.exe")
CLI = [str(DOCKER), "--host", "npipe:////./pipe/dockerDesktopLinuxEngine"]
FLAGS = ["--network", "none", "--ipc", "private", "--read-only", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges", "--memory", "512m", "--memory-swap", "512m", "--cpus", "1",
         "--pids-limit", "64", "--user", "65532:65532", "--restart", "no", "--ulimit", "core=0:0",
         "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", "--log-driver", "none"]
RUNTIME = """
import errno,json,os,platform,socket,ssl,sys
import langgraph.graph, orjson, ormsgpack, pydantic_core, zstandard
from pathlib import Path
status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines())
assert sys.version_info[:3] == (3,14,10)
assert os.getuid()==os.getgid()==65532
assert all(int(status[key].strip(),16)==0 for key in ('CapEff','CapPrm','CapBnd','CapAmb'))
assert status['NoNewPrivs'].strip()=='1' and status['Seccomp'].strip()=='2'
assert [name for _,name in socket.if_nameindex()]==['lo']
assert Path('/sys/fs/cgroup/pids.max').read_text().strip()=='64'
assert Path('/sys/fs/cgroup/memory.max').read_text().strip()=='536870912'
assert Path('/sys/fs/cgroup/cpu.max').read_text().split()==['100000','100000']
secret_name=sys.argv[1]
paths=('/var/run/docker.sock','/mnt/c/Users','/run/desktop/mnt/host/c/Users','/mnt/host',
       '/var/lib/postgresql/data','/var/lib/docker', '/'+secret_name)
assert not any(Path(p).exists() for p in paths)
assert all(k not in os.environ for k in ('DOCKER_HOST','MERCHANT_CHECKPOINT_DSN','NEXT48_CANARY_SECRET',
       'MERCHANT_CHECKPOINT_SIGN','DEEPSEEK_API_KEY','PGPASSWORD'))
try: Path('/opt/worker/write-check').write_text('synthetic')
except OSError as error: assert error.errno in (errno.EROFS,errno.EACCES)
else: raise AssertionError('root write succeeded')
Path('/tmp/write-check').write_text('synthetic')
with socket.socket() as conn:
    conn.settimeout(.5)
    assert conn.connect_ex(('192.0.2.1',5432))==errno.ENETUNREACH
print(json.dumps({'uid':os.getuid(),'gid':os.getgid(),'seccomp':int(status['Seccomp']),
      'noNewPrivs':True,'capabilityMasks':'zero','interfaces':['lo'],'cpuQuota':1,'memoryBytes':536870912,
      'pidLimit':64,'openssl':ssl.OPENSSL_VERSION,'python':platform.python_version(),'arch':platform.machine(),
      'nativeImports':['orjson','ormsgpack','pydantic_core','zstandard'],'langgraph':True,
      'readOnlyRoot':True,'tmpfsWrite':True,'hostMountsAbsent':True,'socketAndCanaryAbsent':True,
      'reservedNetworkProbe':'ENETUNREACH','implicitDevShm':'private Docker runtime filesystem'}))
"""


def command(*args, timeout=20):
    result = subprocess.run(CLI + list(args), capture_output=True, encoding="utf8", errors="replace", timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed (exit={result.returncode}): {result.stderr[-900:]}")
    return result.stdout.strip()


def inspect(container):
    return json.loads(command("container", "inspect", "--format",
                              '[{{json .Name}},{{json .Config.Labels}},{{json .Image}},{{json .State}},{{json .Mounts}}]',
                              container))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("run")
    p.add_argument("image")
    p.add_argument("output", type=Path)
    args = p.parse_args()
    assert re.fullmatch(r"next48-[0-9]{8}-[a-f0-9]{8}", args.run)
    assert re.fullmatch(r"sha256:[a-f0-9]{64}", args.image)
    assert sha256(DOCKER.read_bytes()).hexdigest() == "6c699720bb9523dedb9eb5d22a49951ea9210dbdb1314a3554029eee9be76896"
    assert command("info", "--format", "{{.ID}}|{{.OSType}}") == "64e12014-ba14-475a-b69c-35812e2579a1|linux"
    labels = {"run-id": args.run, "project": "llmall-agent", "stage": "next48", "environment": "synthetic"}
    report = {"scope": "SYNTHETIC", "run": args.run, "image": args.image, "cases": {}, "cleanup": {}}

    def run(name, code, argv=(), stop=False):
        full_name = "llmall-agent-" + args.run + "-" + name
        label_flags = [item for key, value in labels.items() for item in ("--label", f"{key}={value}")]
        start = time.monotonic()
        container = command("create", "--name", full_name, *label_flags, *FLAGS, "--platform", "linux/amd64",
                            "--entrypoint", "/opt/venv/bin/python", args.image, "-I", "-B", "-c", code, *argv)
        create_ms = round((time.monotonic() - start) * 1000, 3)
        assert re.fullmatch(r"[a-f0-9]{64}", container)
        try:
            snapshot = inspect(container)
            assert snapshot[:3] == ["/" + full_name, labels, args.image] and not snapshot[4]
            if stop:
                command("start", container)
                assert inspect(container)[3]["Running"]
                command("stop", "--timeout", "1", container)
                exit_code, stdout = None, ""
            else:
                attached = subprocess.run(CLI + ["start", "--attach", container], capture_output=True, encoding="utf8",
                                          errors="replace", timeout=30)
                exit_code, stdout = attached.returncode, attached.stdout
                if name == "runtime" and exit_code != 0:
                    raise RuntimeError("runtime assertions failed: " + attached.stderr[-1200:])
            actual = inspect(container)[3]
            assert actual["Status"] == "exited" and not actual["Running"]
            return {"containerId": container, "cliExit": exit_code, "containerExit": actual["ExitCode"],
                    "oomKilled": actual["OOMKilled"], "createMs": create_ms, "stdout": (json.loads(stdout) if stdout else None)}
        finally:
            identity = inspect(container)
            assert identity[:3] == ["/" + full_name, labels, args.image]
            if identity[3]["Running"]:
                command("stop", "--timeout", "1", container)
            command("rm", container)
            report["cleanup"][name] = True

    try:
        with tempfile.TemporaryDirectory(prefix="next48-synthetic-") as temp:
            marker = Path(temp) / (args.run + "-synthetic-marker")
            marker.write_text("SYNTHETIC_TEST_SECRET", encoding="ascii")
            report["cases"]["runtime"] = run("runtime", RUNTIME, (marker.name,))
        report["cases"]["exit"] = run("exit", "raise SystemExit(47)")
        assert report["cases"]["exit"]["containerExit"] == 47
        report["cases"]["timeout"] = run("timeout", "import time; time.sleep(60)", stop=True)
        report["cases"]["oom"] = run("oom", "bytearray(640 * 1024 * 1024)")
        assert report["cases"]["oom"]["oomKilled"] and report["cases"]["oom"]["containerExit"] != 0
        report["status"] = "PASS"
    except Exception as error:
        report["status"] = "BLOCKED"
        report["error"] = str(error)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf8")
    print(report["status"], report.get("error", ""))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
