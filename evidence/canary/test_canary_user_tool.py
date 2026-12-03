"""Windows DPAPI and Runner interoperability using temporary synthetic state."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import hmac
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import canary_user_tool as tool
import run_live_canary as runner
import user_key_store
import windows_boundary as boundary


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@unittest.skipUnless(os.name == "nt", "Windows CurrentUser DPAPI required")
class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        # The stock TEMP path on this host does not meet the Runner's ancestor ACL guard.
        directory = tempfile.TemporaryDirectory(
            prefix="next40-user-fixture-", dir=boundary.current_state_root().parent,
        )
        self.addCleanup(directory.cleanup)
        self.state_root = Path(directory.name) / "state"
        self.sid = boundary.current_user_sid()

    def test_initialization_decrypts_with_existing_runner_and_preserves_original(self):
        fingerprint = tool.initialize_state(boundary, self.state_root, self.sid)
        protected_path = self.state_root / "user-key.dpapi"
        protected = protected_path.read_bytes()
        with user_key_store.read_user_key(self.state_root, self.sid) as key:
            self.assertEqual(len(key), 32)
            self.assertEqual(sha256(key).hexdigest(), fingerprint)
            self.assertFalse(bytes(key) in protected)
        self.assertFalse(any(key))

        with self.assertRaisesRegex(tool.ToolError, "^USER_KEY_ALREADY_EXISTS$"):
            tool.initialize_state(boundary, self.state_root, self.sid)
        self.assertTrue(protected_path.read_bytes() == protected)
        self.assertEqual([item.name for item in self.state_root.iterdir()], ["user-key.dpapi"])

    def test_wrong_sid_cannot_initialize(self):
        with self.assertRaisesRegex(tool.ToolError, "^USER_ACCOUNT_MISMATCH$"):
            tool.initialize_state(boundary, self.state_root, "S-1-5-18")
        self.assertFalse(self.state_root.exists())

    def test_concurrent_publication_cannot_replace_winner(self):
        barrier = Barrier(2)
        tool._create_private_root(boundary, self.state_root, self.sid)

        def initialize(index):
            protected, fingerprint = tool._protect_random_key(boundary)
            try:
                with boundary.private_state_directory(self.state_root):
                    barrier.wait(timeout=10)
                    tool._publish_private_key(boundary, self.state_root / f"synthetic-{index}.tmp",
                                              self.sid, protected)
                return fingerprint
            except tool.ToolError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(initialize, range(2)))
        self.assertIn("USER_KEY_ALREADY_EXISTS", outcomes)
        with user_key_store.read_user_key(self.state_root, self.sid) as key:
            self.assertCountEqual(outcomes, [sha256(key).hexdigest(), "USER_KEY_ALREADY_EXISTS"])
        self.assertEqual([item.name for item in self.state_root.iterdir()], ["user-key.dpapi"])

    def test_existing_directory_with_inherited_profile_acl_is_rejected(self):
        self.state_root.mkdir()
        with self.assertRaisesRegex(boundary.BoundaryError, "^STATE_(ACL|OWNER)_UNSAFE$"):
            tool.initialize_state(boundary, self.state_root, self.sid)
        self.assertFalse((self.state_root / "user-key.dpapi").exists())

    def test_no_attached_console_refuses_confirmation_even_with_piped_input(self):
        program = """
import sys
sys.path.insert(0, sys.argv[1])
from canary_user_tool import _human_console, ToolError
try:
    with _human_console():
        pass
except ToolError as error:
    print(str(error), file=sys.stderr)
    sys.exit(2)
"""
        for flags in (subprocess.DETACHED_PROCESS, subprocess.CREATE_NO_WINDOW):
            with self.subTest(flags=flags):
                process = subprocess.run(
                    [sys._base_executable, "-I", "-B", "-c", program, str(Path(__file__).parent)],
                    cwd=Path(__file__).parent, input=b"INITIALIZE CANARY USER\n",
                    creationflags=flags, capture_output=True, check=False, timeout=10,
                )
                self.assertEqual(process.returncode, 2)
                self.assertEqual(process.stdout, b"")
                self.assertEqual(process.stderr.strip(), b"USER_CONSOLE_REQUIRED")


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.frozen = runner.load_frozen(runner.ROOT)
        self.identity = SimpleNamespace(head="1" * 40, manifest_sha256="2" * 64)
        policy = runner.provider_policy_fields(self.frozen, self.identity.head)
        self.policy = canonical(policy)
        self.scope = {
            **policy,
            "candidateManifestSha256": self.identity.manifest_sha256,
            "policySha256": sha256(self.policy).hexdigest(),
        }
        self.review = {
            "decision": "APPROVE_TECHNICAL_SCOPE",
            "taskId": runner.TASK_ID,
            "runId": runner.RUN_ID,
            "scopeSha256": sha256(canonical(self.scope)).hexdigest(),
            "candidateHead": self.identity.head,
            "requestSha256": list(self.frozen.digests),
            "policySha256": sha256(self.policy).hexdigest(),
            "approvalType": "CONVERSATION_AUDIT_RECORD",
            "cryptographicSignature": False,
        }

    def prepare(self, audit, policy=None):
        return tool.prepare_scope(
            runner, self.frozen, self.identity, audit,
            self.policy if policy is None else policy,
        )

    def test_scope_rejects_flag_hash_head_and_order_changes_before_confirmation(self):
        for changed in (
            {"cryptographicSignature": True},
            {"candidateHead": "3" * 40},
            {"scopeSha256": "4" * 64},
            {"requestSha256": list(reversed(self.frozen.digests))},
        ):
            with self.subTest(changed=tuple(changed)):
                with self.assertRaisesRegex(runner.Refusal, "^CHATGPT_REVIEW_INVALID$"):
                    self.prepare(canonical({**self.review, **changed}))
        with self.assertRaisesRegex(runner.Refusal, "^PROVIDER_POLICY_INVALID$"):
            self.prepare(canonical(self.review), self.policy + b"\n")
        with self.assertRaisesRegex(runner.Refusal, "^CHATGPT_REVIEW_INVALID$"):
            self.prepare(b'{"cryptographicSignature":false,' + canonical(self.review)[1:])

    def test_confirmation_shows_both_digests_and_refuses_a_mismatched_phrase(self):
        audit = canonical(self.review)
        console = StringIO()
        with self.assertRaisesRegex(tool.ToolError, "^USER_CONFIRMATION_REQUIRED$"):
            tool.confirm_scope(self.scope, audit, StringIO("yes\n"), console)
        shown = console.getvalue()
        for item in (
            runner.TASK_ID, runner.RUN_ID, self.identity.head, self.identity.manifest_sha256,
            *self.frozen.digests, runner.ENDPOINT, runner.MODEL, runner.VERSION, "12000",
            "1200", "0.32", "0.64", sha256(audit).hexdigest(),
        ):
            self.assertIn(item, shown)
        phrase = f"AUTHORIZE {runner.RUN_ID} {sha256(audit).hexdigest()[:12]}\n"
        tool.confirm_scope(self.scope, audit, StringIO(phrase), StringIO())

    def test_receipt_contains_only_canonical_approval_and_mac_and_verifies_in_runner(self):
        audit = canonical(self.review)
        prepared, _ = self.prepare(audit)
        key = bytearray(os.urandom(32))
        try:
            pins = {"USER": sha256(key).hexdigest()}
            now = int(time.time())
            with patch.object(tool.time, "time", return_value=now):
                result = tool.sign_scope(runner, self.frozen, self.identity, audit, self.policy, prepared, key, pins)
            self.assertEqual(set(result), {"userApproval", "userMac"})
            receipt = result["userApproval"].encode()
            record = json.loads(receipt)
            self.assertEqual(record["expires"], now + 300)
            self.assertTrue(receipt == canonical(record))
            self.assertTrue(hmac.compare_digest(result["userMac"], hmac.new(key, receipt, sha256).hexdigest()))
            self.assertEqual(runner._approval_scope(self.frozen, self.identity, audit, receipt, lambda: self.policy)[0],
                             now + 300)
            with self.assertRaisesRegex(runner.Refusal, "^USER_AUTHORITY_UNTRUSTED$"):
                tool.sign_scope(runner, self.frozen, self.identity, audit, self.policy, prepared, key,
                                {"USER": "0" * 64})
        finally:
            key[:] = b"\0" * len(key)


if __name__ == "__main__":
    unittest.main()
