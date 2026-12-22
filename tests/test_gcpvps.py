from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

SCRIPT_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / ".agents"
    / "skills"
    / "gcp-vps-skill"
    / "scripts"
)
sys.path.insert(0, str(SCRIPT_DIR))

import client_tools  # noqa: E402
import gcpvps  # noqa: E402
import vps_ops  # noqa: E402


class FakeGcloud:
    """Deterministic mock for GcloudRunner.run()."""

    def __init__(self, responses: dict[tuple[str, ...], gcpvps.CommandResult] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> gcpvps.CommandResult:
        self.calls.append(argv)
        # Match by prefix of args (excluding binary and --project=...)
        cleaned = tuple(a for a in argv[1:] if not a.startswith("--project="))
        if cleaned in self.responses:
            return self.responses[cleaned]
        for key, res in self.responses.items():
            if cleaned[: len(key)] == key:
                return res
        return gcpvps.CommandResult(returncode=0, stdout="[]", stderr="", argv=argv)


class TestCostEstimate(unittest.TestCase):
    def test_asia_e2_micro_16h_within_pro_credit(self) -> None:
        est = gcpvps.estimate_monthly_cost(
            region="asia-east1",
            machine_type="e2-micro",
            hours_per_day=16.0,
            disk_gb=10,
            credit_usd=10.0,
        )
        self.assertTrue(est["within_credit"])
        self.assertAlmostEqual(est["breakdown_usd"]["disk"], 0.40, places=2)
        self.assertEqual(est["breakdown_usd"]["egress"], 0.0)
        self.assertLess(est["total_usd"], 8.5)
        self.assertGreater(est["total_usd"], 7.0)

    def test_asia_e2_micro_24h_slightly_over_pro_credit(self) -> None:
        est = gcpvps.estimate_monthly_cost(
            region="asia-east1",
            machine_type="e2-micro",
            hours_per_day=24.0,
            disk_gb=10,
            credit_usd=10.0,
        )
        self.assertFalse(est["within_credit"])
        self.assertGreater(est["total_usd"], 10.5)
        self.assertLess(est["total_usd"], 12.0)

    def test_us_west1_always_free_keeps_ipv4_charge(self) -> None:
        est = gcpvps.estimate_monthly_cost(
            region="us-west1",
            machine_type="e2-micro",
            hours_per_day=24.0,
            disk_gb=30,
            credit_usd=10.0,
        )
        self.assertTrue(est["always_free_compute_applied"])
        self.assertTrue(est["always_free_disk_applied"])
        self.assertEqual(est["breakdown_usd"]["compute"], 0.0)
        self.assertEqual(est["breakdown_usd"]["disk"], 0.0)
        self.assertAlmostEqual(est["breakdown_usd"]["external_ipv4"], 3.65, places=2)
        self.assertTrue(est["within_credit"])

    def test_premium_network_warns_and_bills_egress(self) -> None:
        est = gcpvps.estimate_monthly_cost(
            region="asia-east1",
            machine_type="e2-micro",
            hours_per_day=16.0,
            network_tier="PREMIUM",
            egress_gb=51.0,
            credit_usd=10.0,
        )
        self.assertFalse(est["within_credit"])
        self.assertAlmostEqual(est["breakdown_usd"]["egress"], 11.50, places=2)
        self.assertTrue(any("PREMIUM" in w for w in est["warnings"]))


class TestCreateGuardrails(unittest.TestCase):
    def test_default_create_enforces_standard_tier_and_disk(self) -> None:
        args, region, zone = gcpvps.build_create_args(
            name="vps-tw",
            region="asia-east1",
            zone=None,
            machine_type="e2-micro",
            disk_gb=10,
            disk_type="pd-standard",
            network_tier="STANDARD",
            image_family="debian-12",
            image_project="debian-cloud",
            spot=False,
            schedule="daily-sleep",
            tags=None,
            allow_premium=False,
            allow_non_standard_disk=False,
        )
        self.assertEqual(region, "asia-east1")
        self.assertEqual(zone, "asia-east1-b")
        self.assertIn("--network-tier=STANDARD", args)
        self.assertIn("--boot-disk-type=pd-standard", args)
        self.assertIn("--boot-disk-size=10GB", args)
        self.assertIn("--labels=managed-by=gcp-vps-skill", args)
        self.assertIn("--resource-policies=daily-sleep", args)

    def test_refuses_premium_without_override(self) -> None:
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.build_create_args(
                name="vps-tw",
                region="asia-east1",
                zone=None,
                machine_type="e2-micro",
                disk_gb=10,
                disk_type="pd-standard",
                network_tier="PREMIUM",
                image_family="debian-12",
                image_project="debian-cloud",
                spot=False,
                schedule=None,
                tags=None,
                allow_premium=False,
                allow_non_standard_disk=False,
            )

    def test_refuses_ssd_without_override(self) -> None:
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.build_create_args(
                name="vps-tw",
                region="asia-east1",
                zone=None,
                machine_type="e2-micro",
                disk_gb=10,
                disk_type="pd-ssd",
                network_tier="STANDARD",
                image_family="debian-12",
                image_project="debian-cloud",
                spot=False,
                schedule=None,
                tags=None,
                allow_premium=False,
                allow_non_standard_disk=False,
            )

    def test_spot_flags_added(self) -> None:
        args, _, _ = gcpvps.build_create_args(
            name="vps-spot",
            region="asia-northeast1",
            zone=None,
            machine_type="e2-micro",
            disk_gb=10,
            disk_type="pd-standard",
            network_tier="STANDARD",
            image_family="debian-12",
            image_project="debian-cloud",
            spot=True,
            schedule=None,
            tags=None,
            allow_premium=False,
            allow_non_standard_disk=False,
        )
        self.assertIn("--provisioning-model=SPOT", args)
        self.assertIn("--instance-termination-action=STOP", args)

    def test_invalid_name_and_zone_mismatch(self) -> None:
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.validate_instance_name("Bad_Name")
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.resolve_zone("asia-east1", "us-west1-b")


class TestAuditAnalyzer(unittest.TestCase):
    def test_detects_all_major_billing_traps(self) -> None:
        instances = [
            {
                "name": "vps-bad",
                "zone": "https://.../zones/asia-east1-b",
                "status": "RUNNING",
                "machineType": ".../e2-micro",
                "networkInterfaces": [
                    {"accessConfigs": [{"natIP": "1.2.3.4", "networkTier": "PREMIUM"}]}
                ],
                "disks": [{"boot": True, "diskSizeGb": "10", "source": ".../vps-bad"}],
                "labels": {"managed-by": "gcp-vps-skill"},
            },
            {
                "name": "vps-second",
                "zone": "https://.../zones/asia-northeast1-b",
                "status": "RUNNING",
                "machineType": ".../e2-micro",
                "networkInterfaces": [
                    {"accessConfigs": [{"natIP": "5.6.7.8", "networkTier": "STANDARD"}]}
                ],
                "disks": [{"boot": True, "diskSizeGb": "10", "source": ".../vps-second"}],
                "resourcePolicies": [".../daily-sleep"],
                "labels": {"managed-by": "gcp-vps-skill"},
            },
        ]
        disks = [
            {"name": "vps-bad", "zone": ".../asia-east1-b", "type": ".../pd-balanced", "sizeGb": "20", "users": ["vm"]},
            {"name": "old-orphan", "zone": ".../us-west1-b", "type": ".../pd-standard", "sizeGb": "30", "users": []},
        ]
        addresses = [
            {"name": "idle-ip", "region": ".../asia-east1", "addressType": "EXTERNAL", "status": "RESERVED", "address": "9.9.9.9"},
            {"name": "bound-ip", "region": ".../asia-east1", "addressType": "EXTERNAL", "status": "IN_USE", "address": "1.2.3.4"},
        ]

        report = gcpvps.analyze_audit(instances, disks, addresses)
        codes = {f["code"] for f in report["findings"]}
        self.assertIn("PREMIUM_NETWORK_TIER", codes)
        self.assertIn("UNUSED_STATIC_IP", codes)
        self.assertIn("MULTIPLE_RUNNING_VMS", codes)
        self.assertIn("NO_INSTANCE_SCHEDULE", codes)
        self.assertIn("NON_STANDARD_DISK", codes)
        self.assertIn("ORPHANED_DISK", codes)
        self.assertIn("STATIC_IP_IN_USE", codes)
        self.assertEqual(report["summary"]["high_count"], 2)


class TestMockedWorkflows(unittest.TestCase):
    def test_switch_region_stops_old_and_starts_target(self) -> None:
        raw_vms = [
            {
                "name": "vps-tw",
                "zone": ".../zones/asia-east1-b",
                "status": "RUNNING",
                "machineType": ".../e2-micro",
                "labels": {"managed-by": "gcp-vps-skill"},
                "networkInterfaces": [{"accessConfigs": [{"natIP": "1.1.1.1", "networkTier": "STANDARD"}]}],
            },
            {
                "name": "vps-jp",
                "zone": ".../zones/asia-northeast1-b",
                "status": "TERMINATED",
                "machineType": ".../e2-micro",
                "labels": {"managed-by": "gcp-vps-skill"},
                "networkInterfaces": [{"accessConfigs": [{"networkTier": "STANDARD"}]}],
            },
        ]
        started_jp = dict(raw_vms[1], status="RUNNING")
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(raw_vms), "", []
                ),
                ("compute", "instances", "describe", "vps-jp", "--zone=asia-northeast1-b", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(started_jp), "", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        args = gcpvps.build_parser().parse_args(
            ["switch-region", "--target-region", "asia-northeast1"]
        )
        res = gcpvps.dispatch(args, runner)
        self.assertEqual(res["stopped"], ["vps-tw (asia-east1-b)"])
        self.assertEqual(res["target_action"], "start")
        # Verify stop happened BEFORE start
        actions = [c[3] for c in fake.calls if len(c) > 3 and c[1] == "compute" and c[2] == "instances"]
        self.assertLess(actions.index("stop"), actions.index("start"))

    def test_schedule_grant_iam_builds_service_agent_binding(self) -> None:
        fake = FakeGcloud(
            {
                ("projects", "describe", "demo-proj", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"projectId": "demo-proj", "projectNumber": "1234567890"}), "", []
                )
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        args = gcpvps.build_parser().parse_args(["schedule", "grant-iam", "--dry-run"])
        res = gcpvps.dispatch(args, runner)
        self.assertEqual(
            res["member"],
            "serviceAccount:service-1234567890@compute-system.iam.gserviceaccount.com",
        )
        self.assertEqual(res["role"], "roles/compute.instanceAdmin.v1")
        self.assertTrue(res["dry_run"])

    def test_doctor_reports_missing_gcloud_cleanly(self) -> None:
        runner = gcpvps.GcloudRunner(gcloud_bin="")
        args = gcpvps.build_parser().parse_args(["doctor"])
        res = gcpvps.cmd_doctor(runner, args, network_checker=lambda: (True, "ok"))
        self.assertFalse(res["ok"])
        by_name = {c["name"]: c["status"] for c in res["checks"]}
        self.assertEqual(by_name["gcloud_cli"], "FAIL")

    def test_global_flags_work_before_and_after_subcommand(self) -> None:
        parser = gcpvps.build_parser()
        a1 = parser.parse_args(["--json", "--project", "p1", "create", "--name", "vps-tw", "--dry-run"])
        self.assertTrue(a1.json)
        self.assertEqual(a1.project, "p1")

        a2 = parser.parse_args(["create", "--name", "vps-tw", "--dry-run", "--json", "--project", "p2"])
        self.assertTrue(a2.json)
        self.assertEqual(a2.project, "p2")

        a3 = parser.parse_args(["schedule", "create", "--name", "s1", "--region", "asia-east1", "--stop-cron", "0 1 * * *", "--json"])
        self.assertTrue(a3.json)

        a4 = parser.parse_args(["ssh", "vps-usw1", "--zone", "us-west1-b", "--command", "uname -a", "--dry-run"])
        self.assertEqual(a4.command, "ssh")
        self.assertEqual(a4.remote_command, "uname -a")

    def test_projects_with_billing_and_compute_api_error_translation(self) -> None:
        fake = FakeGcloud(
            {
                ("projects", "list", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps([{"projectId": "p1", "name": "Demo", "projectNumber": "999"}]),
                    "",
                    [],
                ),
                ("billing", "projects", "describe", "p1", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps({"billingEnabled": True, "billingAccountName": "billingAccounts/AAA"}),
                    "",
                    [],
                ),
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(
                    1,
                    "",
                    "ERROR: API [compute.googleapis.com] not enabled on project [p1].",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="p1", exec_func=fake, gcloud_bin="gcloud")
        args = gcpvps.build_parser().parse_args(["projects", "--with-billing"])
        res = gcpvps.dispatch(args, runner)
        self.assertEqual(len(res["projects"]), 1)
        self.assertTrue(res["projects"][0]["billing_enabled"])

        list_args = gcpvps.build_parser().parse_args(["list"])
        with self.assertRaises(gcpvps.GcpVpsError) as ctx:
            gcpvps.dispatch(list_args, runner)
        self.assertIn("enable-api", str(ctx.exception))


class TestPostProvisionAndTraffic(unittest.TestCase):
    def test_bootstrap_preset_basic_and_hardening(self) -> None:
        script = vps_ops.build_bootstrap_script(
            enable_bbr=True,
            swap_mb=1024,
            install_vnstat=True,
            unattended_upgrades=True,
            install_fail2ban=True,
            harden_ssh=True,
        )
        self.assertIn("tcp_congestion_control=bbr", script)
        self.assertIn("fallocate -l 1024M /swapfile", script)
        self.assertIn("vnstat", script)
        self.assertIn("fail2ban", script)
        self.assertIn("sshd -t", script)
        encoded = vps_ops.encode_remote_script(script)
        self.assertNotIn("\n", encoded)
        self.assertTrue(encoded.startswith("echo "))
        self.assertTrue(encoded.endswith(" | base64 -d | bash"))

    def test_bootstrap_requires_at_least_one_module(self) -> None:
        runner = gcpvps.GcloudRunner(project="p1", exec_func=FakeGcloud(), gcloud_bin="gcloud")
        args = gcpvps.build_parser().parse_args(["bootstrap", "vps-tw", "--zone", "asia-east1-b", "--dry-run"])
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(args, runner)

    def test_firewall_validation_and_dry_run(self) -> None:
        self.assertEqual(
            vps_ops.validate_ports_spec("tcp:443, udp:443", gcpvps.GcpVpsError),
            "tcp:443,udp:443",
        )
        with self.assertRaises(gcpvps.GcpVpsError):
            vps_ops.validate_ports_spec("icmp:all", gcpvps.GcpVpsError)

        runner = gcpvps.GcloudRunner(project="p1", exec_func=FakeGcloud(), gcloud_bin="gcloud")
        args = gcpvps.build_parser().parse_args(
            [
                "firewall",
                "open",
                "--name",
                "allow-vps-https",
                "--ports",
                "tcp:443,udp:443",
                "--tag",
                "vps-edge",
                "--instance",
                "vps-tw",
                "--zone",
                "asia-east1-b",
                "--dry-run",
            ]
        )
        res = gcpvps.dispatch(args, runner)
        self.assertEqual(len(res["commands"]), 2)
        self.assertIn("--rules=tcp:443,udp:443", res["commands"][0])
        self.assertIn("add-tags", res["commands"][1])

    def test_traffic_monitoring_aggregation_and_thresholds(self) -> None:
        gib = 1024 ** 3
        sent = [
            {
                "resource": {"labels": {"instance_id": "111", "zone": "asia-east1-b"}},
                "metric": {"labels": {"instance_name": "vps-tw"}},
                "points": [{"value": {"int64Value": str(150 * gib)}}],
            }
        ]
        recv = [
            {
                "resource": {"labels": {"instance_id": "111", "zone": "asia-east1-b"}},
                "metric": {"labels": {"instance_name": "vps-tw"}},
                "points": [{"value": {"int64Value": str(25 * gib)}}],
            }
        ]
        summary = vps_ops.summarize_monitoring_timeseries(sent, recv)
        self.assertAlmostEqual(summary["total_egress_gib"], 150.0, places=2)
        self.assertAlmostEqual(summary["total_ingress_gib"], 25.0, places=2)
        self.assertAlmostEqual(summary["free_quota_used_pct"], 75.0, places=1)
        self.assertEqual(summary["status"], "WARN")

    def test_parse_vnstat_oneline(self) -> None:
        gib = 1024 ** 3
        line = f"1;ens4;2026-12-22;{2*gib};{5*gib};{7*gib};100;2026-12;{20*gib};{40*gib};{60*gib};200;{30*gib};{50*gib};{80*gib}"
        parsed = vps_ops.parse_vnstat_oneline(line)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["interface"], "ens4")
        self.assertAlmostEqual(parsed["month"]["tx_gib"], 40.0, places=2)


class TestClientTools(unittest.TestCase):
    def test_detect_existing_running_client_blocks_download_prompt(self) -> None:
        res = client_tools.detect_local_clients(
            running_procs={"clash-verge.exe"},
            check_system_proxy=False,
        )
        self.assertTrue(res["has_existing_client"])
        self.assertFalse(res["should_prompt_download"])
        self.assertTrue(any(d["id"] == "clash-verge-rev" and d["running"] for d in res["detected"]))

    def test_detect_active_local_proxy_blocks_duplicate_download(self) -> None:
        res = client_tools.detect_local_clients(
            running_procs=set(),
            active_local_proxy="127.0.0.1:7890",
        )
        self.assertTrue(res["has_existing_client"])
        self.assertFalse(res["should_prompt_download"])
        self.assertEqual(res["active_local_proxy"], "127.0.0.1:7890")

    def test_export_profile_and_update_ip_preserves_other_nodes(self) -> None:
        yaml_text = client_tools.generate_clash_profile_template(
            proxy_name="vps-tw",
            server="1.2.3.4",
            port=1080,
            proxy_type="socks5",
        )
        combined = yaml_text.replace(
            "proxy-groups:",
            '  - name: "other-node"\n    type: socks5\n    server: 9.9.9.9\n    port: 1080\n\nproxy-groups:',
        )
        updated, count = client_tools.update_yaml_server_ip(
            combined, "35.194.88.99", proxy_name="vps-tw"
        )
        self.assertEqual(count, 1)
        self.assertIn("server: 35.194.88.99", updated)
        self.assertIn("server: 9.9.9.9", updated)

    def test_loopback_profile_injects_and_updates_bypass_ip_rule(self) -> None:
        yaml_text = client_tools.generate_clash_profile_template(
            proxy_name="vps-usw1-ssh",
            server="127.0.0.1",
            port=10808,
            proxy_type="socks5",
            bypass_ip="35.212.186.89",
        )
        self.assertIn("IP-CIDR,35.212.186.89/32,DIRECT,no-resolve # gcp-vps-bypass-ip", yaml_text)
        updated, count = client_tools.update_yaml_server_ip(
            yaml_text, "35.212.99.10", proxy_name="vps-usw1-ssh"
        )
        self.assertEqual(count, 1)
        self.assertIn("server: 127.0.0.1", updated)
        self.assertIn("IP-CIDR,35.212.99.10/32,DIRECT,no-resolve # gcp-vps-bypass-ip", updated)

    def test_vless_reality_and_hy2_yaml_export(self) -> None:
        vless_yaml = client_tools.generate_clash_profile_template(
            proxy_name="gcp-jp",
            server="35.213.2.153",
            port=443,
            proxy_type="vless",
            uuid="test-uuid",
            sni="dl.google.com",
            flow="xtls-rprx-vision",
            public_key="PUBKEY123",
            short_id="abcd1234",
        )
        self.assertIn("flow: xtls-rprx-vision", vless_yaml)
        self.assertIn("public-key: PUBKEY123", vless_yaml)
        self.assertIn("short-id: abcd1234", vless_yaml)

        hy2_yaml = client_tools.generate_clash_profile_template(
            proxy_name="gcp-jp-hy2",
            server="35.213.2.153",
            port=443,
            proxy_type="hysteria2",
            password="pass",
            sni="dl.google.com",
            insecure=True,
        )
        self.assertIn("skip-cert-verify: true", hy2_yaml)


class TestPreflightAndErrors(unittest.TestCase):
    def test_preflight_flags_zero_quota_and_missing_schedule_iam(self) -> None:
        fake = FakeGcloud(
            {
                ("auth", "list", "--filter=status:ACTIVE", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps([{"account": "u@example.com"}]), "", []
                ),
                ("billing", "projects", "describe", "p1", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"billingEnabled": True, "billingAccountName": "billingAccounts/AAA"}), "", []
                ),
                ("services", "list", "--enabled", "--filter=config.name:compute.googleapis.com", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps([{"config": {"name": "compute.googleapis.com"}}]), "", []
                ),
                ("compute", "regions", "describe", "asia-northeast1", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        {
                            "quotas": [
                                {"metric": "CPUS", "limit": 8.0, "usage": 0.0},
                                {"metric": "IN_USE_ADDRESSES", "limit": 0.0, "usage": 0.0},
                            ]
                        }
                    ),
                    "",
                    [],
                ),
                ("projects", "describe", "p1", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"projectId": "p1", "projectNumber": "777"}), "", []
                ),
                ("projects", "get-iam-policy", "p1", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"bindings": []}), "", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="p1", exec_func=fake, gcloud_bin="gcloud")
        args = gcpvps.build_parser().parse_args(
            ["preflight", "--region", "asia-northeast1", "--for-schedule"]
        )
        res = gcpvps.cmd_preflight(runner, args, network_checker=lambda: (True, "ok"))
        self.assertFalse(res["ok"])
        by_name = {c["name"]: c["status"] for c in res["checks"]}
        self.assertEqual(by_name["region_quota(asia-northeast1)"], "FAIL")
        self.assertEqual(by_name["schedule_service_agent_iam"], "FAIL")

    def test_audit_flags_missing_schedule_iam_as_high(self) -> None:
        instances = [
            {
                "name": "vps-jp",
                "zone": ".../asia-northeast1-b",
                "status": "RUNNING",
                "machineType": ".../e2-micro",
                "networkInterfaces": [{"accessConfigs": [{"networkTier": "STANDARD"}]}],
                "resourcePolicies": [".../daily-sleep"],
                "labels": {"managed-by": "gcp-vps-skill"},
            }
        ]
        report = gcpvps.analyze_audit(instances, [], [], schedule_iam_granted=False)
        codes = {f["code"]: f["severity"] for f in report["findings"]}
        self.assertEqual(codes.get("SCHEDULE_IAM_MISSING"), "HIGH")

    def test_friendly_error_translations(self) -> None:
        fake = FakeGcloud(
            {
                ("compute", "instances", "create"): gcpvps.CommandResult(
                    1, "", "ERROR: QUOTA_EXCEEDED for IN_USE_ADDRESSES", []
                ),
                ("compute", "ssh"): gcpvps.CommandResult(
                    1, "", "FATAL ERROR: Remote side unexpectedly closed network connection", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="p1", exec_func=fake, gcloud_bin="gcloud")
        with self.assertRaises(gcpvps.GcpVpsError) as c1:
            runner.run(["compute", "instances", "create"])
        self.assertIn("配额不足", str(c1.exception))
        with self.assertRaises(gcpvps.GcpVpsError) as c2:
            runner.run(["compute", "ssh"])
        self.assertIn("10–15 秒", str(c2.exception))

    def test_cli_update_ip_creates_backup_and_updates_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prof = pathlib.Path(td) / "vps.yaml"
            prof.write_text(
                client_tools.generate_clash_profile_template(
                    proxy_name="vps-tw", server="1.1.1.1", port=1080
                ),
                encoding="utf-8",
            )
            runner = gcpvps.GcloudRunner(project="p1", exec_func=FakeGcloud(), gcloud_bin="gcloud")
            args = gcpvps.build_parser().parse_args(
                ["client", "update-ip", "--profile", str(prof), "--server", "35.220.1.2"]
            )
            res = gcpvps.dispatch(args, runner)
            self.assertEqual(res["updated_entries"], 1)
            self.assertTrue(pathlib.Path(res["backup"]).is_file())
            self.assertIn("server: 35.220.1.2", prof.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
