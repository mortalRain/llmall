"""Closed R2 deployment-shape check. No credential or transport is configured here."""
from errno import EHOSTUNREACH, ENETUNREACH
import json
import os
from pathlib import Path
import socket
import sys

from merchant_slice.c2_linux_worker import DockerC2Worker
from merchant_slice.c2_production_gate import (
    C2_MOCK, C2_PRODUCTION_BLOCKED, C2_PRODUCTION_READY, CREDENTIAL_BLOCKER,
    EGRESS_BLOCKER, GateDenied, TRUST_BLOCKER,
)


def probe_isolation():
    if (os.geteuid(), os.getegid()) != (65532, 65532):
        raise RuntimeError("C2_PREFLIGHT_INVALID_USER")
    if not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise RuntimeError("C2_PREFLIGHT_WRITABLE_ROOT")
    forbidden = ("/run/c2-secret", "/run/secrets", "/var/run/docker.sock")
    if any(Path(p).exists() for p in forbidden):
        raise RuntimeError("C2_PREFLIGHT_FORBIDDEN_MOUNT")
    if any(name.startswith(("DEEPSEEK_", "OPENAI_", "AWS_", "VAULT_"))
           or name.lower() in {"http_proxy", "https_proxy", "all_proxy"}
           for name in os.environ):
        raise RuntimeError("C2_PREFLIGHT_FORBIDDEN_ENVIRONMENT")
    interfaces = sorted(os.listdir("/sys/class/net"))
    routes = Path("/proc/net/route").read_text(encoding="ascii").splitlines()
    if interfaces != ["lo"] or len(routes) != 1:
        raise RuntimeError("C2_PREFLIGHT_NETWORK_NOT_ISOLATED")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as canary:
        try:
            canary.connect(("192.0.2.1", 443))
        except OSError as error:
            if error.errno not in (ENETUNREACH, EHOSTUNREACH):
                raise RuntimeError("C2_PREFLIGHT_CANARY_UNEXPECTED") from None
            return {"uid": 65532, "gid": 65532, "interfaces": interfaces,
                    "forbiddenMountPresent": False, "readOnlyRoot": True,
                    "canaryErrno": error.errno}
    raise RuntimeError("C2_PREFLIGHT_CANARY_CONNECTED")


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in {"worker", "recovery-probe"}:
        raise RuntimeError("C2_PREFLIGHT_ARGUMENTS_INVALID")
    mode, role = sys.argv[1:]
    evidence = probe_isolation()
    if mode == C2_MOCK:
        reason = "C2_PREFLIGHT_MOCK_FORBIDDEN"
    elif mode not in (C2_PRODUCTION_BLOCKED, C2_PRODUCTION_READY):
        reason = "C2_PROVIDER_MODE_INVALID"
    else:
        # Run the real provider entry gate. A production attempt must stop
        # before the original worker can inspect the session or its inputs.
        try:
            DockerC2Worker(Path("/unmounted")).execute(None, None, None, mode=mode)
        except GateDenied as error:
            reason = str(error)
        else:
            raise RuntimeError("C2_PREFLIGHT_PRODUCTION_ADMITTED")
    print(json.dumps({"role": role, "mode": mode if mode in (
        C2_PRODUCTION_BLOCKED, C2_PRODUCTION_READY, C2_MOCK) else "INVALID",
        "status": C2_PRODUCTION_BLOCKED, "reason": reason,
        "blockers": [TRUST_BLOCKER, CREDENTIAL_BLOCKER, EGRESS_BLOCKER],
        "runtime": evidence, "realModelRequests": 0, "realCredentialReads": 0}))
    return 78


if __name__ == "__main__":
    raise SystemExit(main())
