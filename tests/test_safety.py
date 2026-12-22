"""Offline regression tests for confirmation, isolation and partial failures."""
from __future__ import annotations

import json
import pathlib
import sys
import unittest
from unittest.mock import MagicMock, patch

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / ".agents/skills/gcp-vps-skill/scripts"
sys.path.insert(0, str(SCRIPTS))
import client_tools  # noqa: E402
import gcpvps as g  # noqa: E402


def instance(name, ident, *, managed=True, tags=(), policy=None, zone="asia-east1-b"):
    return {
        "name": name, "id": str(ident), "zone": zone, "status": "RUNNING",
        "networkInterfaces": [{"network": "global/networks/default"}],
        "labels": {"managed-by": "gcp-vps-skill"} if managed else {},
        "tags": {"items": list(tags)},
        "resourcePolicies": [policy] if policy else [],
        "disks": [{"source": "disks/boot", "boot": True, "autoDelete": True}],
    }


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.parse = g.build_parser().parse_args
        self.vm = instance("home", 101)
        self.runner = g.GcloudRunner(project="test-one", exec_func=self.execute, gcloud_bin="mock")
        self.calls = []
        self.replies = {
            ("compute", "instances", "describe", "home"): self.vm,
            ("compute", "instances", "list"): [self.vm],
            ("auth", "list"): [{"account": "test@example.invalid"}],
            ("billing", "projects", "describe"): {"billingEnabled": True},
            ("services", "list"): [{"config": {"name": "compute.googleapis.com"}}],
            ("compute", "regions", "describe"): {"quotas": [
                {"metric": name, "limit": 16, "usage": 0} for name in ("CPUS", "IN_USE_ADDRESSES")
            ]},
            ("projects", "describe"): {"projectNumber": "123"},
            ("projects", "get-iam-policy"): {"bindings": []},
        }
        online = patch.object(g, "check_google_api_reachability", return_value=(True, "mock"))
        online.start()
        self.addCleanup(online.stop)

    def execute(self, argv):
        args = tuple(x for x in argv[1:] if not x.startswith(("--format=", "--project=")))
        self.calls.append(args)
        if args[:3] == ("config", "get-value", "project"):
            return g.CommandResult(0, "test-one\n", "", argv)
        for prefix, response in self.replies.items():
            if args[:len(prefix)] == prefix:
                if isinstance(response, Exception):
                    raise response
                if isinstance(response, str):
                    return g.CommandResult(1, "", response, argv)
                return g.CommandResult(0, json.dumps(response), "", argv)
        return g.CommandResult(0, "[]", "", argv)

    def run_cmd(self, *args):
        return g.dispatch(self.parse(args), self.runner)

    def actions(self, action):
        return [a[3] for a in self.calls if a[:3] == ("compute", "instances", action)]

    def test_delete_snapshot_binds_project_id_disk_and_keep_options(self):
        self.runner.project = None
        args = ("delete", "home", "--zone", self.vm["zone"])
        preview = self.run_cmd(*args, "--dry-run")
        self.assertEqual(preview["project"], "test-one")
        confirm = (*args, "--confirm-delete", "--plan-id", preview["plan_id"])
        with self.assertRaises(g.GcpVpsError):
            self.run_cmd(*args, "--confirm-delete")
        with self.assertRaises(g.GcpVpsError):
            self.run_cmd(*confirm, "--keep-all-disks")
        with patch.object(self.runner, "project", "test-two"), self.assertRaises(g.GcpVpsError):
            self.run_cmd(*confirm)
        with patch.dict(self.vm, id="999"), self.assertRaises(g.GcpVpsError):
            self.run_cmd(*confirm)
        with patch.dict(self.vm["disks"][0], autoDelete=False), self.assertRaises(g.GcpVpsError):
            self.run_cmd(*confirm)
        self.assertFalse(self.actions("delete"))
        self.run_cmd(*confirm)
        self.assertEqual(self.actions("delete"), ["home"])

    def test_schedule_delete_checks_id_and_plan(self):
        policy = {"id": "812", "name": "wake", "instanceSchedulePolicy": {"timeZone": "UTC"}}
        self.replies["compute", "resource-policies", "describe"] = policy
        args = ("schedule", "delete", "--name", "wake", "--region", "asia-east1")
        plan = self.run_cmd(*args, "--dry-run")["plan_id"]
        with patch.dict(policy, id="813"), self.assertRaises(g.GcpVpsError):
            self.run_cmd(*args, "--confirm-delete", "--plan-id", plan)
        self.assertEqual(self.run_cmd(*args, "--confirm-delete", "--plan-id", plan)["deleted"], "wake")

    def test_all_ssh_routes_check_ownership(self):
        self.vm["labels"] = {}
        for args in (("ssh", "home", "--command", "hostname"), ("maintain", "home"),
                     ("traffic", "--via-ssh", "--instance", "home")):
            with self.subTest(args=args), self.assertRaises(g.GcpVpsError):
                self.run_cmd(*args, "--zone", self.vm["zone"])
        self.assertFalse(any(a[:2] == ("compute", "ssh") for a in self.calls))
        self.run_cmd("ssh", "home", "--zone", self.vm["zone"], "--command", "hostname", "--allow-unmanaged")
        self.assertEqual(self.calls[-1][:3], ("compute", "ssh", "home"))

    def test_direct_create_checks_billing_and_rejects_unpriced_by_default(self):
        self.replies["compute", "instances", "describe", "new"] = "HTTP 404"
        self.replies["compute", "instances", "create", "new"] = [instance("new", 102)]
        create = ("create", "--name", "new")
        with patch.dict(self.replies, {("billing", "projects", "describe"): "HTTP 403"}):
            with self.assertRaisesRegex(g.GcpVpsError, "billing_enabled"):
                self.run_cmd(*create)
        large = (*create, "--machine-type", "e2-standard-8")
        with self.assertRaisesRegex(g.GcpVpsError, "accept-unknown-price"):
            self.run_cmd(*large)
        self.assertFalse(self.actions("create"))
        self.assertFalse(self.run_cmd(*large, "--accept-unknown-price")["pricing_known"])
        self.assertEqual(self.actions("create"), ["new"])

    def test_schedule_custom_role_checked_by_permissions(self):
        name = "projects/test-one/roles/gcpVpsScheduler"
        self.replies["projects", "get-iam-policy"] = {"bindings": [{
            "role": name, "members": ["serviceAccount:service-123@compute-system.iam.gserviceaccount.com"],
        }]}
        permissions = ["compute.instances.start"]
        self.replies["iam", "roles", "describe"] = {"name": name, "includedPermissions": permissions}
        check = ("preflight", "--for-schedule", "--skip-client-detect")
        self.assertFalse(self.run_cmd(*check)["ok"])
        permissions.append("compute.instances.stop")
        self.assertTrue(self.run_cmd(*check)["ok"])

    def prepare_switch(self):
        self.replies["compute", "instances", "list"] = [
            instance("first", 1, policy="timer"), instance("second", 2, policy="timer"),
        ]
        self.replies["compute", "resource-policies", "list"] = [
            {"name": "timer", "region": "asia-east1", "instanceSchedulePolicy": {}}
        ]
        return ("switch-region", "--target-region", "asia-northeast1", "--create-if-missing")

    def test_switch_checks_price_and_quota_before_old_vm_writes(self):
        args = self.prepare_switch()
        with self.assertRaisesRegex(g.GcpVpsError, "accept-unknown-price"):
            self.run_cmd(*args, "--machine-type", "e2-standard-8")
        self.replies["compute", "regions", "describe"] = {"quotas": []}
        with self.assertRaisesRegex(g.GcpVpsError, "region_quota"):
            self.run_cmd(*args)
        self.assertFalse(self.actions("remove-resource-policies") or self.actions("stop") or self.actions("create"))

    def test_partial_detach_restores_first_only(self):
        args = self.prepare_switch()
        self.replies["compute", "instances", "remove-resource-policies", "second"] = "denied"
        with self.assertRaisesRegex(g.GcpVpsError, "自动回滚"):
            self.run_cmd(*args)
        self.assertEqual(self.actions("add-resource-policies"), ["first"])
        self.assertFalse(self.actions("stop"))

    def test_failed_undo_does_not_skip_other_recovery_actions(self):
        args = self.prepare_switch()
        self.replies["compute", "instances", "stop", "second"] = "denied"
        self.replies["compute", "instances", "start", "first"] = g.GcpVpsTimeout("mock timeout")
        with self.assertRaisesRegex(g.GcpVpsError, "mock timeout"):
            self.run_cmd(*args)
        self.assertEqual(self.actions("start"), ["first"])
        self.assertEqual(self.actions("add-resource-policies"), ["second", "first"])
        self.assertFalse(self.actions("create"))

    def test_timed_out_stop_reconciles_by_instance_id(self):
        args = self.prepare_switch()
        self.replies["compute", "instances", "stop", "second"] = g.GcpVpsTimeout("timeout")
        self.replies["compute", "instances", "describe", "second"] = dict(
            instance("second", 2), status="TERMINATED"
        )
        with self.assertRaisesRegex(g.GcpVpsError, "自动回滚"):
            self.run_cmd(*args)
        self.assertEqual(self.actions("start"), ["second", "first"])

    def test_target_already_running_after_timeout_does_not_restart_old(self):
        args = self.prepare_switch()
        dest = instance("destination", 3, zone="asia-northeast1-b")
        self.replies["compute", "instances", "list"].append(dict(dest, status="TERMINATED"))
        self.replies["compute", "instances", "start", "destination"] = g.GcpVpsTimeout("timeout")
        self.replies["compute", "instances", "describe", "destination"] = dest
        with self.assertRaisesRegex(g.GcpVpsError, "RUNNING"):
            self.run_cmd(*args)
        self.assertEqual(self.actions("start"), ["destination"])
        self.assertFalse(self.actions("add-resource-policies"))

    def test_timeout_reading_started_target_does_not_restart_old(self):
        args = self.prepare_switch()
        dest = instance("destination", 3, zone="asia-northeast1-b")
        self.replies["compute", "instances", "list"].append(dict(dest, status="TERMINATED"))
        self.replies["compute", "instances", "describe", "destination"] = g.GcpVpsTimeout("timeout")
        result = self.run_cmd(*args)
        self.assertEqual(result["active_instance"]["status"], "UNKNOWN")
        self.assertEqual(self.actions("start"), ["destination"])

    def firewall_args(self):
        return ("firewall", "open", "--name", "https-test", "--tag", "web", "--ports", "tcp:443",
                "--instance", "home", "--zone", self.vm["zone"], "--source-ranges", "192.0.2.1/32")

    def test_shared_firewall_tag_must_be_approved_for_exact_targets(self):
        other = instance("other", 2, managed=False, tags=["web"])
        separate = instance("separate", 3, tags=["web"])
        separate["networkInterfaces"][0]["network"] = "global/networks/other-network"
        self.replies["compute", "instances", "list"] = [self.vm, other, separate]
        args = self.firewall_args()
        plan = self.run_cmd(*args, "--dry-run")
        self.assertEqual(plan["shared_targets"], ["other (asia-east1-b)"])
        with self.assertRaises(g.GcpVpsError):
            self.run_cmd(*args)
        approved = (*args, "--plan-id", plan["plan_id"], "--allow-shared-tag")
        with patch.dict(other, id="1001"), self.assertRaises(g.GcpVpsError):
            self.run_cmd(*approved)
        self.assertFalse(any(a[:3] == ("compute", "firewall-rules", "create") for a in self.calls))
        self.assertEqual(self.run_cmd(*approved)["affected_instances"], plan["affected_instances"])

    def managed_rule(self):
        rule = {"name": "https-test", "id": "17", "network": "global/networks/default",
                "targetTags": ["web"], "direction": "INGRESS", "allowed": [{"IPProtocol": "tcp"}],
                "description": "Managed by gcp-vps-skill"}
        self.replies["compute", "firewall-rules", "describe"] = rule
        return rule

    def test_close_only_matching_managed_firewall(self):
        rule = self.managed_rule()
        args = ("firewall", "close", "--name", "https-test")
        plan = self.run_cmd(*args, "--dry-run")
        approved = (*args, "--confirm-delete", "--plan-id", plan["plan_id"])
        for change in ({"description": "other"}, {"id": "42"}, {"targetTags": ["prod"]}):
            with patch.dict(rule, change), self.assertRaises(g.GcpVpsError):
                self.run_cmd(*approved)
        self.assertEqual(self.run_cmd(*approved)["deleted_rule"], "https-test")

    def test_firewall_add_tags_failure_cleans_up_only_matching_rule(self):
        rule = self.managed_rule()
        self.replies["compute", "firewall-rules", "create"] = [dict(rule)]
        self.replies["compute", "instances", "add-tags"] = "denied"
        with patch.dict(rule, id="new-id"), self.assertRaisesRegex(g.GcpVpsError, "未能撤销"):
            self.run_cmd(*self.firewall_args())
        with self.assertRaisesRegex(g.GcpVpsError, "已撤销"):
            self.run_cmd(*self.firewall_args())
        self.assertEqual(sum(a[:3] == ("compute", "firewall-rules", "delete") for a in self.calls), 1)


class LocalSafetyTests(unittest.TestCase):
    @patch.object(g.socket, "create_connection")
    @patch.object(g.ssl, "create_default_context")
    def test_verified_tls_precedes_proxy_auth_and_failure_never_downgrades(self, context, connect):
        args = ("proxy.invalid", 443, "example.invalid", 443, 4.0)
        auth = dict(username="test", password="dummy", tls=True)
        plain = connect.return_value.__enter__.return_value
        wrap = context.return_value.wrap_socket
        wrap.side_effect = g.ssl.SSLCertVerificationError("certificate error")
        self.assertFalse(g._probe_http_proxy_connect(*args, **auth)[0])
        plain.sendall.assert_not_called()
        wrap.assert_called_once_with(plain, server_hostname="proxy.invalid")
        wrap.side_effect = None
        encrypted = MagicMock()
        wrap.return_value = encrypted
        encrypted.recv.return_value = b"HTTP/1.1 200 OK\r\n"
        self.assertTrue(g._probe_http_proxy_connect(*args, **auth)[0])
        plain.sendall.assert_not_called()
        self.assertIn(b"Proxy-Authorization:", encrypted.sendall.call_args.args[0])

    @patch.object(g.socket, "create_connection")
    def test_cleartext_proxy_never_receives_password(self, connect):
        ok, detail = g._probe_http_proxy_connect(
            "proxy.invalid", 80, "example.invalid", 443, 4.0, username="test", password="dummy"
        )
        self.assertFalse(ok)
        self.assertNotIn("dummy", detail)
        connect.assert_not_called()

    def test_yaml_field_order_and_duplicate_names(self):
        text = ("proxies:\r\n  - name: A\r\n    server: 192.0.2.1 # leave comment\r\n"
                "  - type: http\r\n    name: B\r\n    server: 192.0.2.2\r\n")
        changed, n = client_tools.update_yaml_server_ip(text, "192.0.2.9", proxy_name="A")
        self.assertEqual(n, 1)
        self.assertEqual(changed, text.replace("192.0.2.1", "192.0.2.9"))
        with self.assertRaises(ValueError):
            client_tools.update_yaml_server_ip(text.replace("name: B", "name: A"), "192.0.2.9", proxy_name="A")

    def test_ambiguous_profiles_are_not_rewritten(self):
        for body in ("  - name: a\n    server: x\n    server: y\n",
                     "  - {name: a, server: x}\n", "  - name: a\n    type: http\n"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                client_tools.update_yaml_server_ip("proxies:\n"+body, "192.0.2.9", proxy_name="a")
