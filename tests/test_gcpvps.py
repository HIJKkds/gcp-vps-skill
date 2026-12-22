from __future__ import annotations

import json
import pathlib
import sys
import unittest

SCRIPT_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / ".agents"
    / "skills"
    / "gcp-vps-skill"
    / "scripts"
)
sys.path.insert(0, str(SCRIPT_DIR))

import gcpvps  # noqa: E402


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
        res = gcpvps.dispatch(args, runner)
        self.assertFalse(res["ok"])
        self.assertEqual(res["checks"][0]["status"], "FAIL")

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


if __name__ == "__main__":
    unittest.main()
