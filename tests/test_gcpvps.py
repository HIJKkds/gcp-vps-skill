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
            egress_gb=50.0,
            credit_usd=10.0,
        )
        self.assertFalse(est["within_credit"])
        # Premium to China has 0 GiB free (Always Free 1 GiB excludes China & Australia)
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
        self.assertIn("--no-service-account", args)
        self.assertIn("--no-scopes", args)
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

        fake_fw = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        [
                            {
                                "id": "10",
                                "name": "vps-tw",
                                "zone": ".../zones/asia-east1-b",
                                "labels": {"managed-by": "gcp-vps-skill"},
                                "tags": {"items": []},
                            }
                        ]
                    ),
                    "",
                    [],
                ),
                ("compute", "instances", "describe", "vps-tw", "--zone=asia-east1-b", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        {
                            "id": "10",
                            "name": "vps-tw",
                            "zone": ".../zones/asia-east1-b",
                            "labels": {"managed-by": "gcp-vps-skill"},
                        }
                    ),
                    "",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="p1", exec_func=fake_fw, gcloud_bin="gcloud")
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
                "--source-ranges",
                "0.0.0.0/0",
                "--allow-public",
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


class TestAuditRegressionSuite(unittest.TestCase):
    """Anti-regression tests for all 15 offline security/pricing/permission audit findings."""

    def test_1_switch_region_rejects_unmanaged_target_and_detaches_old_schedule(self) -> None:
        vms = [
            {
                "id": "101",
                "name": "stranger-vm",
                "zone": ".../zones/asia-east1-a",
                "status": "TERMINATED",
                "labels": {},
            },
            {
                "id": "102",
                "name": "old-managed",
                "zone": ".../zones/us-west1-b",
                "status": "RUNNING",
                "labels": {"managed-by": "gcp-vps-skill"},
                "resourcePolicies": [".../daily-timer"],
            },
        ]
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(vms), "", []),
                ("compute", "resource-policies", "list", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        [
                            {
                                "name": "daily-timer",
                                "region": ".../regions/us-west1",
                                "instanceSchedulePolicy": {"timeZone": "Asia/Shanghai"},
                            }
                        ]
                    ),
                    "",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        # Without --create-if-missing, must NOT pick stranger-vm
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(["switch-region", "--target-region", "asia-east1", "--dry-run"]),
                runner,
            )
        # With --create-if-missing, must create new managed VM (not start stranger) AND detach old schedule
        plan = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(
                ["switch-region", "--target-region", "asia-east1", "--create-if-missing", "--dry-run"]
            ),
            runner,
        )
        self.assertEqual(plan["target_action"], "create")
        self.assertNotEqual(plan["target_name"], "stranger-vm")
        self.assertEqual(plan["detaching_schedules"], ["old-managed:daily-timer"])
        self.assertTrue(any("remove-resource-policies" in c for c in plan["commands"]))
        self.assertTrue(all("--project=demo-proj" in c for c in plan["commands"]))

    def test_2_delete_blocks_unmanaged_and_requires_confirm(self) -> None:
        unmanaged = {"id": "201", "name": "prod-db", "zone": ".../asia-east1-a", "labels": {}}
        managed = {
            "id": "202",
            "name": "vps-tw",
            "zone": ".../asia-east1-b",
            "labels": {"managed-by": "gcp-vps-skill"},
            "disks": [{"boot": True, "source": ".../vps-tw", "autoDelete": True, "diskSizeGb": "10"}],
        }
        fake = FakeGcloud(
            {
                ("compute", "instances", "describe", "prod-db", "--zone=asia-east1-a", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(unmanaged), "", []
                ),
                ("compute", "instances", "describe", "vps-tw", "--zone=asia-east1-b", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(managed), "", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        # Must block unmanaged VM even with --zone
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(["delete", "prod-db", "--zone", "asia-east1-a", "--confirm-delete"]),
                runner,
            )
        # Must block managed VM without --confirm-delete
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(["delete", "vps-tw", "--zone", "asia-east1-b"]),
                runner,
            )
        # Dry-run shows project, instance_id, and disk autoDelete
        dry = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(["delete", "vps-tw", "--zone", "asia-east1-b", "--dry-run"]),
            runner,
        )
        self.assertEqual(dry["instance_id"], "202")
        self.assertIn("--project=demo-proj", dry["command"])
        self.assertTrue(dry["boot_disk_auto_delete"])

    def test_3_create_unknown_machine_returns_none_not_e2_micro_and_includes_project(self) -> None:
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=FakeGcloud(), gcloud_bin="gcloud")
        big = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(
                ["create", "--name", "big-vm", "--machine-type", "e2-standard-8", "--dry-run"]
            ),
            runner,
        )
        self.assertFalse(big["pricing_known"])
        self.assertIsNone(big["estimated_monthly_usd"])
        self.assertIn("--project=demo-proj", big["command"])
        self.assertIn("--no-service-account", big["command"])

    def test_4_firewall_requires_source_ranges_and_public_opt_in(self) -> None:
        vms = [{"id": "1", "name": "vps-tw", "zone": ".../asia-east1-b", "tags": {"items": ["vps-edge"]}}]
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(vms), "", []),
                ("compute", "resource-policies", "list", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        [
                            {
                                "name": "daily-timer",
                                "region": ".../regions/us-west1",
                                "instanceSchedulePolicy": {"timeZone": "Asia/Shanghai"},
                            }
                        ]
                    ),
                    "",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        # 0.0.0.0/0 without --allow-public must fail
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(
                    ["firewall", "open", "--name", "fw1", "--ports", "tcp:443", "--tag", "vps-edge", "--source-ranges", "0.0.0.0/0"]
                ),
                runner,
            )
        # With --allow-public, dry-run lists affected instances and includes --project
        res = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(
                [
                    "firewall",
                    "open",
                    "--name",
                    "fw1",
                    "--ports",
                    "tcp:443",
                    "--tag",
                    "vps-edge",
                    "--source-ranges",
                    "0.0.0.0/0",
                    "--allow-public",
                    "--dry-run",
                ]
            ),
            runner,
        )
        self.assertEqual(res["affected_instances"], ["vps-tw (asia-east1-b)"])
        self.assertIn("--project=demo-proj", res["commands"][0])

    def test_5_proxy_redaction_and_real_probe(self) -> None:
        from unittest.mock import patch

        with patch.dict("os.environ", {"HTTPS_PROXY": "http://user:dummy-secret@127.0.0.1:8888"}, clear=False):
            with patch.object(gcpvps, "_probe_tcp", return_value=(False, "refused")):
                ok, detail = gcpvps.check_google_api_reachability()
                self.assertFalse(ok)
                self.assertNotIn("dummy-secret", detail)
                self.assertIn("127.0.0.1:8888", detail)

    def test_6_iam_custom_readonly_role_not_accepted_and_grant_defaults_preview(self) -> None:
        fake = FakeGcloud(
            {
                ("projects", "describe", "demo-proj", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"projectId": "demo-proj", "projectNumber": "123"}), "", []
                ),
                ("projects", "get-iam-policy", "demo-proj", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        {
                            "bindings": [
                                {
                                    "role": "projects/demo-proj/roles/InstanceReadOnly",
                                    "members": ["serviceAccount:service-123@compute-system.iam.gserviceaccount.com"],
                                }
                            ]
                        }
                    ),
                    "",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        iam = gcpvps.check_service_agent_iam(runner, "demo-proj")
        self.assertEqual(iam["status"], "UNKNOWN")
        self.assertIsNone(iam["granted"])

        # grant-iam without --apply must NOT execute add-iam-policy-binding
        fake.calls.clear()
        grant_preview = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(["schedule", "grant-iam"]),
            runner,
        )
        self.assertFalse(grant_preview["applied"])
        self.assertTrue(grant_preview["least_privilege_commands"])
        self.assertFalse(any("add-iam-policy-binding" in c for c in fake.calls))

    def test_7_preflight_unknown_blocks_ready_and_main_returns_nonzero(self) -> None:
        import contextlib
        import io
        from unittest.mock import patch

        fake = FakeGcloud(
            {
                ("auth", "list", "--filter=status:ACTIVE", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps([{"account": "u@example.com"}]), "", []
                ),
                ("services", "list", "--enabled", "--filter=config.name:compute.googleapis.com", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps([{"config": {"name": "compute.googleapis.com"}}]), "", []
                ),
                ("billing", "projects", "describe", "demo-proj", "--format=json"): gcpvps.CommandResult(
                    1, "", "denied", []
                ),
                ("compute", "regions", "describe", "asia-east1", "--format=json"): gcpvps.CommandResult(
                    1, "", "denied", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        pre = gcpvps.cmd_preflight(
            runner,
            gcpvps.build_parser().parse_args(["preflight", "--region", "asia-east1", "--for-schedule", "--skip-client-detect"]),
            network_checker=lambda: (True, "ok"),
        )
        self.assertFalse(pre["ok"])
        self.assertFalse(pre["ready_to_provision"])

        buf = io.StringIO()
        with patch.object(gcpvps, "check_google_api_reachability", return_value=(True, "ok")), contextlib.redirect_stdout(buf):
            code = gcpvps.main(["preflight", "--region", "asia-east1", "--skip-client-detect", "--json"], runner=runner)
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(buf.getvalue())["ok"])

    def test_8_export_profile_redacts_secrets_and_update_ip_blocks_multinode(self) -> None:
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=FakeGcloud(), gcloud_bin="gcloud")
        res = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(
                ["client", "export-profile", "--type", "socks5", "--port", "1080", "--server", "192.0.2.11", "--password", "dummy-secret", "--dry-run"]
            ),
            runner,
        )
        self.assertNotIn("dummy-secret", res["yaml"])
        self.assertIn("<REDACTED>", res["yaml"])

        multi_yaml = "proxies:\n  - name: A\n    server: 192.0.2.1\n  - name: B\n    server: 192.0.2.2\n"
        with self.assertRaises(ValueError):
            client_tools.update_yaml_server_ip(multi_yaml, "192.0.2.3")

    def test_9_standard_source_region_overage_and_regional_pricing(self) -> None:
        # asia-east1 250 GiB Standard -> 50 GiB * $0.11 = $5.50 (NOT $11.50)
        est_tw = gcpvps.estimate_monthly_cost(region="asia-east1", egress_gb=250.0)
        self.assertAlmostEqual(est_tw["breakdown_usd"]["egress"], 5.50, places=2)
        # us-west1 250 GiB Standard -> 50 GiB * $0.085 = $4.25
        est_us = gcpvps.estimate_monthly_cost(region="us-west1", egress_gb=250.0)
        self.assertAlmostEqual(est_us["breakdown_usd"]["egress"], 4.25, places=2)
        # Tokyo 24h on-demand e2-micro + 10 GiB pd-standard + IPv4 = ~$12.01
        est_jp = gcpvps.estimate_monthly_cost(region="asia-northeast1", hours_per_day=24.0, disk_gb=10)
        self.assertAlmostEqual(est_jp["total_usd"], 12.01, places=2)
        # Premium 1 GiB to China = $0.23 (0 GiB free)
        est_prem = gcpvps.estimate_monthly_cost(region="asia-east1", network_tier="PREMIUM", egress_gb=1.0)
        self.assertAlmostEqual(est_prem["breakdown_usd"]["egress"], 0.23, places=2)
        # Spot VM marks credit eligibility unknown (excluded from developer credits)
        est_spot = gcpvps.estimate_monthly_cost(region="asia-east1", spot=True)
        self.assertIsNone(est_spot["within_credit"])
        self.assertTrue(any("排除项" in w for w in est_spot["warnings"]))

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

    def test_10_switch_region_target_conflict_aborts_before_stopping_old(self) -> None:
        vms = [
            {
                "id": "1",
                "name": "vps-tw",
                "zone": ".../zones/asia-east1-b",
                "status": "RUNNING",
                "labels": {"managed-by": "gcp-vps-skill"},
                "resourcePolicies": [".../regions/asia-east1/resourcePolicies/daily-tw"],
            },
            {
                "id": "2",
                "name": "vps-jp",
                "zone": ".../zones/asia-northeast1-b",
                "status": "TERMINATED",
                "labels": {},  # unmanaged collision with default target name vps-jp
            },
        ]
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(vms), "", []),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        with self.assertRaises(gcpvps.GcpVpsError) as ctx:
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(
                    ["switch-region", "--target-region", "asia-northeast1", "--create-if-missing"]
                ),
                runner,
            )
        self.assertIn("已存在同名实例", str(ctx.exception))
        # Must NOT have stopped old VM or detached any policy before failing
        self.assertFalse(any("stop" in c for c in fake.calls))
        self.assertFalse(any("remove-resource-policies" in c for c in fake.calls))

    def test_11_switch_region_zone_filter_stopped_schedules_unmanaged_isolation_and_rollback(self) -> None:
        vms = [
            {
                "id": "1",
                "name": "vps-old-stopped",
                "zone": ".../zones/us-west1-b",
                "status": "TERMINATED",
                "labels": {"managed-by": "gcp-vps-skill"},
                "resourcePolicies": [
                    ".../regions/us-west1/resourcePolicies/sched-us",
                    ".../regions/us-west1/resourcePolicies/snap-us",
                ],
            },
            {
                "id": "2",
                "name": "stranger-running",
                "zone": ".../zones/asia-southeast1-b",
                "status": "RUNNING",
                "labels": {},
                "resourcePolicies": [".../regions/asia-southeast1/resourcePolicies/sched-sg"],
            },
            {
                "id": "3",
                "name": "vps-jp-a",
                "zone": ".../zones/asia-northeast1-a",
                "status": "TERMINATED",
                "labels": {"managed-by": "gcp-vps-skill"},
            },
            {
                "id": "4",
                "name": "vps-jp-b",
                "zone": ".../zones/asia-northeast1-b",
                "status": "TERMINATED",
                "labels": {"managed-by": "gcp-vps-skill"},
            },
        ]
        policies = [
            {"name": "sched-us", "region": ".../regions/us-west1", "instanceSchedulePolicy": {}},
            {"name": "snap-us", "region": ".../regions/us-west1", "snapshotSchedulePolicy": {}},
            {"name": "sched-sg", "region": ".../regions/asia-southeast1", "instanceSchedulePolicy": {}},
        ]
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(vms), "", []),
                ("compute", "resource-policies", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(policies), "", []),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        plan = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(
                [
                    "switch-region",
                    "--target-region",
                    "asia-northeast1",
                    "--target-zone",
                    "asia-northeast1-a",
                    "--stop-all-running",
                    "--dry-run",
                ]
            ),
            runner,
        )
        self.assertEqual(plan["target_name"], "vps-jp-a")
        self.assertEqual(plan["target_zone"], "asia-northeast1-a")
        # Detaches genuine schedule from stopped managed VM, skips snapshot policy, NEVER detaches unmanaged VM policy
        self.assertEqual(plan["detaching_schedules"], ["vps-old-stopped:sched-us"])
        self.assertEqual(plan["stopping"], ["stranger-running (asia-southeast1-b)"])

        # Verify rollback when target start fails
        fake_fail = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(vms), "", []),
                ("compute", "resource-policies", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(policies), "", []),
                ("compute", "instances", "start", "vps-jp-a", "--zone=asia-northeast1-a"): gcpvps.CommandResult(
                    1, "", "ERROR: QUOTA_EXCEEDED", []
                ),
            }
        )
        runner_fail = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake_fail, gcloud_bin="gcloud")
        with self.assertRaises(gcpvps.GcpVpsError) as ctx:
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(
                    [
                        "switch-region",
                        "--target-region",
                        "asia-northeast1",
                        "--target-zone",
                        "asia-northeast1-a",
                        "--stop-all-running",
                    ]
                ),
                runner_fail,
            )
        self.assertIn("自动回滚结果", str(ctx.exception))
        # Rolled back: restarted stranger-running and re-attached sched-us
        self.assertTrue(any("start" in c and "stranger-running" in c for c in fake_fail.calls))
        self.assertTrue(any("add-resource-policies" in c and "vps-old-stopped" in c for c in fake_fail.calls))

    def test_12_firewall_cidr_normalization_union_multitag_and_fail_closed(self) -> None:
        vms = [
            {"id": "1", "name": "vm-a", "zone": ".../asia-east1-b", "labels": {"managed-by": "gcp-vps-skill"}, "tags": {"items": ["tag-a"]}},
            {"id": "2", "name": "vm-b", "zone": ".../asia-east1-b", "labels": {}, "tags": {"items": ["tag-b"]}},
        ]
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(0, json.dumps(vms), "", []),
                ("compute", "instances", "describe", "vm-b", "--zone=asia-east1-b", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(vms[1]), "", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        # Non-canonical IPv6 ::/0 must be blocked without --allow-public
        for bypass_cidr in ("0:0:0:0:0:0:0:0/0", "0.0.0.0/1,128.0.0.0/1", "::/1,8000::/1"):
            with self.assertRaises(gcpvps.GcpVpsError):
                gcpvps.dispatch(
                    gcpvps.build_parser().parse_args(
                        ["firewall", "open", "--name", "fw1", "--ports", "tcp:443", "--tag", "tag-a", "--source-ranges", bypass_cidr]
                    ),
                    runner,
                )
        # Multi-tag matches BOTH vm-a and vm-b
        res = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(
                ["firewall", "open", "--name", "fw1", "--ports", "tcp:443", "--tag", "tag-a,tag-b", "--source-ranges", "203.0.113.5/32", "--dry-run"]
            ),
            runner,
        )
        self.assertEqual(set(res["affected_instances"]), {"vm-a (asia-east1-b)", "vm-b (asia-east1-b)"})
        # Unmanaged --instance must be blocked without --allow-unmanaged
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(
                    ["firewall", "open", "--name", "fw1", "--ports", "tcp:443", "--tag", "tag-a", "--source-ranges", "203.0.113.5/32", "--instance", "vm-b", "--zone", "asia-east1-b"]
                ),
                runner,
            )
        # instances list failure must fail closed
        fake_denied = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(1, "", "PERMISSION_DENIED", []),
            }
        )
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(
                    ["firewall", "open", "--name", "fw1", "--ports", "tcp:443", "--tag", "tag-a", "--source-ranges", "203.0.113.5/32"]
                ),
                gcpvps.GcloudRunner(project="demo-proj", exec_func=fake_denied, gcloud_bin="gcloud"),
            )

    def test_13_delete_exposes_attached_data_disks_and_keep_all_disks(self) -> None:
        vm_with_data = {
            "id": "303",
            "name": "vps-data",
            "zone": ".../asia-east1-b",
            "labels": {"managed-by": "gcp-vps-skill"},
            "disks": [
                {"boot": True, "source": ".../vps-data-boot", "deviceName": "boot", "autoDelete": True, "diskSizeGb": "10"},
                {"boot": False, "source": ".../vps-data-extra", "deviceName": "data1", "autoDelete": True, "diskSizeGb": "50"},
            ],
        }
        fake = FakeGcloud(
            {
                ("compute", "instances", "describe", "vps-data", "--zone=asia-east1-b", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(vm_with_data), "", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        dry_boot = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(["delete", "vps-data", "--zone", "asia-east1-b", "--keep-boot-disk", "--dry-run"]),
            runner,
        )
        self.assertEqual(len(dry_boot["attached_disks"]), 2)
        self.assertTrue(dry_boot["data_disks_at_risk"])
        self.assertIn("vps-data-extra", dry_boot["data_disks_at_risk"][0])

        dry_all = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(["delete", "vps-data", "--zone", "asia-east1-b", "--keep-all-disks", "--dry-run"]),
            runner,
        )
        self.assertEqual(dry_all["data_disks_at_risk"], [])
        self.assertIn("--keep-disks=all", dry_all["command"])

    def test_14_credential_sanitization_and_server_validation(self) -> None:
        fake = FakeGcloud(
            {
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(
                    1,
                    "",
                    "ERROR: proxy http://alice:top-secret-pw@127.0.0.1:8080 failed with token ya29.secretTokenValue12345",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        with self.assertRaises(gcpvps.GcpVpsError) as ctx:
            runner.run_json(["compute", "instances", "list"])
        msg = str(ctx.exception)
        self.assertNotIn("top-secret-pw", msg)
        self.assertNotIn("ya29.secretTokenValue12345", msg)
        self.assertIn("<REDACTED>", msg)

        # --server with embedded credentials must be rejected without echoing credentials
        with self.assertRaises(gcpvps.GcpVpsError) as ctx2:
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(
                    ["client", "export-profile", "--server", "http://bob:my-hidden-pass@1.2.3.4", "--dry-run"]
                ),
                runner,
            )
        self.assertNotIn("my-hidden-pass", str(ctx2.exception))

    def test_15_argparse_disables_abbreviations(self) -> None:
        import contextlib
        import io

        parser = gcpvps.build_parser()
        for abbrev_argv in (
            ["delete", "vps-tw", "--conf"],
            ["schedule", "grant-iam", "--a"],
            ["client", "export-profile", "--server", "1.2.3.4", "--show"],
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args(abbrev_argv)

    def test_16_missing_quota_metrics_return_unknown_and_block_preflight(self) -> None:
        for quotas_payload in ([], [{"metric": "CPUS", "limit": 8.0, "usage": 0.0}]):
            fake = FakeGcloud(
                {
                    ("compute", "regions", "describe", "asia-east1", "--format=json"): gcpvps.CommandResult(
                        0, json.dumps({"quotas": quotas_payload}), "", []
                    ),
                }
            )
            runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
            q = gcpvps.check_region_quotas(runner, "asia-east1")
            self.assertEqual(q["status"], "UNKNOWN")

    def test_17_schedule_delete_verifies_policy_type_and_region(self) -> None:
        fake = FakeGcloud(
            {
                ("compute", "resource-policies", "describe", "snap-pol", "--region=asia-east1", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"name": "snap-pol", "snapshotSchedulePolicy": {}}), "", []
                ),
                ("compute", "resource-policies", "describe", "daily", "--region=asia-northeast1", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps({"name": "daily", "instanceSchedulePolicy": {}}), "", []
                ),
                ("compute", "instances", "list", "--format=json"): gcpvps.CommandResult(
                    0,
                    json.dumps(
                        [
                            {
                                "name": "vps-tw",
                                "zone": ".../zones/asia-east1-b",
                                "resourcePolicies": [".../regions/asia-east1/resourcePolicies/daily"],
                            }
                        ]
                    ),
                    "",
                    [],
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        # Non-schedule policy must be rejected
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(["schedule", "delete", "--name", "snap-pol", "--region", "asia-east1", "--confirm-delete"]),
                runner,
            )
        # Same-named policy in a DIFFERENT region (asia-east1) must NOT block deleting asia-northeast1/daily
        res = gcpvps.dispatch(
            gcpvps.build_parser().parse_args(["schedule", "delete", "--name", "daily", "--region", "asia-northeast1", "--dry-run"]),
            runner,
        )
        self.assertEqual(res["attached_instances"], [])

    def test_18_managed_label_guard_across_start_stop_bootstrap_schedule_bind(self) -> None:
        unmanaged = {"id": "99", "name": "prod-vm", "zone": ".../asia-east1-b", "labels": {}}
        fake = FakeGcloud(
            {
                ("compute", "instances", "describe", "prod-vm", "--zone=asia-east1-b", "--format=json"): gcpvps.CommandResult(
                    0, json.dumps(unmanaged), "", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        for argv in (
            ["start", "prod-vm", "--zone", "asia-east1-b"],
            ["stop", "prod-vm", "--zone", "asia-east1-b"],
            ["bootstrap", "prod-vm", "--zone", "asia-east1-b", "--bbr"],
            ["schedule", "attach", "--policy", "daily", "--instance", "prod-vm", "--zone", "asia-east1-b"],
        ):
            with self.assertRaises(gcpvps.GcpVpsError):
                gcpvps.dispatch(gcpvps.build_parser().parse_args(argv), runner)

    def test_19_create_duplicate_check_fails_closed_on_403(self) -> None:
        fake = FakeGcloud(
            {
                ("compute", "instances", "describe", "vps-tw", "--zone=asia-east1-b", "--format=json"): gcpvps.CommandResult(
                    1, "", "ERROR: PERMISSION_DENIED: compute.instances.get denied", []
                ),
            }
        )
        runner = gcpvps.GcloudRunner(project="demo-proj", exec_func=fake, gcloud_bin="gcloud")
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.dispatch(
                gcpvps.build_parser().parse_args(["create", "--name", "vps-tw", "--region", "asia-east1"]),
                runner,
            )
        self.assertFalse(any("create" in c for c in fake.calls))

    def test_20_estimate_rejects_nan_and_spot_ipv4_and_hk_sync(self) -> None:
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.estimate_monthly_cost(egress_gb=float("nan"))
        with self.assertRaises(gcpvps.GcpVpsError):
            gcpvps.estimate_monthly_cost(hours_per_day=float("inf"))

        spot_est = gcpvps.estimate_monthly_cost(region="asia-east1", hours_per_day=24.0, spot=True)
        # Spot in-use external IPv4 = 0.0025 * 730 = 1.825 -> 1.82 (Python round-half-to-even)
        self.assertAlmostEqual(spot_est["breakdown_usd"]["external_ipv4"], 1.82, places=2)
        self.assertIsNone(spot_est["remaining_credit_usd"])
        self.assertIsNone(spot_est["within_credit"])

        hk_24 = gcpvps.estimate_monthly_cost(region="asia-east2", hours_per_day=24.0)
        hk_16 = gcpvps.estimate_monthly_cost(region="asia-east2", hours_per_day=16.0)
        self.assertAlmostEqual(hk_24["total_usd"], 12.71, places=2)
        self.assertAlmostEqual(hk_16["total_usd"], 8.63, places=2)

    def test_21_client_yaml_mixed_loopback_nonexistent_proxy_and_private_write(self) -> None:
        mixed_yaml = (
            "proxies:\n"
            '  - name: "tunnel"\n'
            '    server: "127.0.0.1"\n'
            "    port: 10808\n"
            '  - name: "direct"\n'
            "    server: 192.0.2.10\n"
            "    port: 443\n"
            "rules:\n"
            "  - IP-CIDR,192.0.2.10/32,DIRECT,no-resolve # gcp-vps-bypass-ip\n"
        )
        # Mixed loopback + normal MUST refuse without --proxy-name
        with self.assertRaises(ValueError):
            client_tools.update_yaml_server_ip(mixed_yaml, "198.51.100.9")

        # Non-existent --proxy-name MUST NOT mutate global bypass rule
        unchanged, count = client_tools.update_yaml_server_ip(
            mixed_yaml, "198.51.100.9", proxy_name="does-not-exist"
        )
        self.assertEqual(count, 0)
        self.assertEqual(unchanged, mixed_yaml)

        # Targeting quoted loopback node updates bypass rule without rewriting 127.0.0.1
        updated_lb, count_lb = client_tools.update_yaml_server_ip(
            mixed_yaml, "198.51.100.9", proxy_name="tunnel"
        )
        self.assertEqual(count_lb, 1)
        self.assertIn('server: "127.0.0.1"', updated_lb)
        self.assertIn("IP-CIDR,198.51.100.9/32,DIRECT,no-resolve # gcp-vps-bypass-ip", updated_lb)


if __name__ == "__main__":
    unittest.main()
