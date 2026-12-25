import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "azure"))
os.environ["AZURE_MANAGER_MASTER_KEY"] = "test-master-key-for-isolated-app-tests-only"
os.environ["AZURE_MANAGER_DATABASE_URI"] = "sqlite:///:memory:"
os.environ["AZURE_MANAGER_SECURE_COOKIE"] = "false"

import app as app_module  # noqa: E402
import azure_auth  # noqa: E402
import cost_management  # noqa: E402
import fleet  # noqa: E402
import function  # noqa: E402
import planner  # noqa: E402
from azure.core.exceptions import ClientAuthenticationError  # noqa: E402


class PlannerEngineTests(unittest.TestCase):
    def test_budget_never_backdates_new_resources_or_ai_allowance(self):
        now = datetime(2026, 12, 15, tzinfo=timezone.utc)
        plan = dict(planner.DEFAULT_PLAN_SETTINGS, credit_balance=80, balance_confirmed=True,
                    balance_updated_at=now-timedelta(days=30), extra_monthly_budget=10,
                    reset_date="2027-01-14", free_until="2027-02-01")
        inv = {"ips": [{"address": "192.0.2.1", "attached": True}], "disks": []}
        old = planner.analyze_subscription_cost([], inv, plan, now=now)
        self.assertEqual(old["estimated_remaining"], 80)
        self.assertIsNone(old["cycle_available"])
        plan["balance_updated_at"] = now
        result = planner.analyze_subscription_cost([], inv, plan, now=now)
        self.assertEqual(result["resource_monthly"], 3.65)
        self.assertEqual(result["cycle_resource_cost"], 3.60)
        self.assertEqual(result["cycle_extra_budget"], 9.86)
        self.assertEqual(result["cycle_available"], 61.54)
        planner.mark_incomplete(result, "未完整同步")
        self.assertIsNone(result["cycle_available"])


    def test_two_vms_use_three_bulk_reads(self):
        compute, network = MagicMock(), MagicMock()
        vms, nics, ips = [], [], []
        for i in range(2):
            root = f"/resourceGroups/test/providers/mock/{i}"
            address = SimpleNamespace(id=root + "/ip", ip_address=f"192.0.2.{i + 1}")
            config = SimpleNamespace(public_ip_address=address, private_ip_address=None)
            nic = SimpleNamespace(id=root + "/nic", ip_configurations=[config])
            vms.append(SimpleNamespace(id=root + "/vm", name=f"vm{i}",
                                       hardware_profile=SimpleNamespace(vm_size="Standard_B2ats_v2"),
                                       instance_view=SimpleNamespace(statuses=[SimpleNamespace(code="PowerState/running")]),
                                       network_profile=SimpleNamespace(network_interfaces=[nic])))
            nics.append(nic)
            ips.append(address)
        compute.virtual_machines.list_all.return_value = vms
        network.network_interfaces.list_all.return_value = nics
        network.public_ip_addresses.list_all.return_value = ips
        result = function._list_vm_details(compute, network)
        self.assertEqual(result[1]["size"], "Standard_B2ats_v2")
        self.assertEqual(result[1]["public_ips"], ["192.0.2.2"])
        self.assertEqual(result[1]["power_state"], "运行中")
        compute.virtual_machines.list_all.assert_called_once_with()
        compute.virtual_machines.instance_view.assert_not_called()
        network.network_interfaces.get.assert_not_called()
        network.public_ip_addresses.get.assert_not_called()

        # Verify split response: list_all() has hardware/network while status_only='true' has instance_view
        full_vm = SimpleNamespace(
            id="/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vmx",
            name="vmx", location="belgiumcentral",
            hardware_profile=SimpleNamespace(vm_size="Standard_B2ats_v2"),
            network_profile=SimpleNamespace(network_interfaces=[SimpleNamespace(id=root + "/nic")]),
        )
        status_vm = SimpleNamespace(
            id="/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vmx",
            name="vmx",
            instance_view=SimpleNamespace(statuses=[SimpleNamespace(code="PowerState/running")]),
        )
        compute2 = MagicMock()
        compute2.virtual_machines.list_all.side_effect = [[full_vm], [status_vm]]
        net2 = MagicMock()
        net2.network_interfaces.get.return_value = SimpleNamespace(ip_configurations=[SimpleNamespace(
            private_ip_address="10.0.0.4",
            public_ip_address=SimpleNamespace(id=root + "/ip"),
        )])
        net2.public_ip_addresses.get.return_value = SimpleNamespace(ip_address="198.51.100.13")
        res2 = function._list_vm_details(compute2, net2)
        self.assertEqual(res2[0]["size"], "Standard_B2ats_v2")
        self.assertEqual(res2[0]["public_ips"], ["198.51.100.13"])
        self.assertEqual(res2[0]["power_state"], "运行中")
        compute2.virtual_machines.instance_view.assert_not_called()

    def test_waiting_request_rechecks_cooldown(self):
        gate = app_module.pacing.RequestGate()
        gate.next_call = 101
        send = MagicMock()
        with patch.object(app_module.pacing.time, "monotonic", return_value=100), \
                patch.object(app_module.pacing.time, "sleep", side_effect=lambda _: setattr(gate, "resume_at", 130)):
            with self.assertRaises(app_module.pacing.CloudBusy):
                gate.send(send)
        send.assert_not_called()

    def test_partial_ip_inventory_counts_visible_addresses_once(self):
        vms = [{"name": "web", "size": "Standard_B1s", "power_state": "Running",
                "public_ips": ["192.0.2.1", "192.0.2.2", "2001:db8::1"]}]
        inv = {"ips": [{"address": "192.0.2.1", "attached": True}], "errors": ["ips"]}
        result = planner.analyze_subscription_cost(vms, inv, planner.DEFAULT_PLAN_SETTINGS)
        self.assertEqual(result["ip_monthly"], 7.30)
        self.assertEqual(result["verdict"], "unconfigured")
        self.assertIsNone(result["runway_days"])

    def test_unknown_price_never_uses_flat_40_dollar_estimate(self):
        items = [{"sku": "Standard_D4s_v5", "with_public_ip": False}]
        result = planner.analyze_subscription_cost([], {}, planner.DEFAULT_PLAN_SETTINGS, items)
        self.assertEqual(result["unpriced_skus"], ["Standard_D4s_v5"])
        self.assertIsNone(result["runway_days"])
        for rate in (.06, .14, .30):
            result = planner.analyze_subscription_cost([], {}, planner.DEFAULT_PLAN_SETTINGS, items,
                                                       live_prices={"Standard_D4s_v5": rate})
            self.assertEqual(result["unpriced_skus"], [])
            self.assertEqual(result["compute_monthly"], round(730 * rate, 2))

    def test_subscription_specific_grants_and_ambiguous_results(self):
        entries = [{"properties": {"subscriptionId": sid, "remainingBudget": {"value": val, "currency": "USD"}}}
                   for sid, val in [("s1", 80), ("s2", 0)]]
        response = MagicMock(status_code=200)
        response.json.return_value = {"value": entries}
        with patch.object(azure_auth.pacing.management, "send", return_value=response):
            self.assertEqual(azure_auth.discover_education_grant(MagicMock(), "S2")["remaining_amount"], 0)
            self.assertFalse(azure_auth.discover_education_grant(MagicMock(), "s3")["ok"])
            self.assertFalse(azure_auth.discover_education_grant(MagicMock())["ok"])
            entries.append(entries[1])
            self.assertFalse(azure_auth.discover_education_grant(MagicMock(), "s2")["ok"])

    def test_explicit_port_modes(self):
        for bad in ("", "  ", "*", "all", "1-65535", ",".join(map(str, range(1, 27)))):
            with self.assertRaises(ValueError):
                function.resolve_nsg_ports("custom", bad)
        self.assertIsNone(function.resolve_nsg_ports("all", ""))
        with self.assertRaises(ValueError):
            function.resolve_nsg_ports("invalid", "")

    def test_existing_group_rejected_and_no_automatic_group_deletion(self):
        with patch.object(function, "ResourceManagementClient") as resources:
            groups = resources.return_value.resource_groups
            groups.check_existence.return_value = True
            with self.assertRaises(RuntimeError):
                function.create_resource_group("s", object(), "existing", "eastus")
            groups.create_or_update.assert_not_called()
            with patch.object(function, "NetworkManagementClient") as network, \
                    patch.object(function, "ComputeManagementClient"):
                network.return_value.virtual_networks.begin_create_or_update.side_effect = RuntimeError("timeout")
                with self.assertRaises(RuntimeError):
                    function.create_or_update_vm("s", object(), "demo", "eastus", "user", "pw",
                                                 "Standard_B1s", "Debian_12_X64", "", 64)
            groups.begin_delete.assert_not_called()

    def test_nsg_preserves_unmanaged_rules_and_refuses_shared_groups(self):
        nic_id = "/resourceGroups/test/providers/x/networkInterfaces/test"
        ref = SimpleNamespace(id=nic_id, primary=True)
        nic = SimpleNamespace(network_security_group=SimpleNamespace(id="/resourceGroups/test/providers/x/nsg/name"))
        keep = SimpleNamespace(name="policy", direction="Inbound", priority=3000)
        nsg = SimpleNamespace(network_interfaces=[ref], subnets=[], security_rules=[keep], tags={"owner":"team"})
        with patch.object(function, "NetworkManagementClient") as network, \
                patch.object(function, "ComputeManagementClient") as compute:
            compute.return_value.virtual_machines.get.return_value.network_profile.network_interfaces = [ref]
            network.return_value.network_interfaces.get.return_value = nic
            groups = network.return_value.network_security_groups
            groups.get.return_value = nsg
            function.update_vm_nsg_ports("s", object(), "test", "name", "22")
            self.assertIs(nsg.security_rules[0], keep)
            self.assertEqual(nsg.security_rules[1]["priority"], 3001)
            self.assertEqual(nsg.tags["owner"], "team")
            self.assertEqual(nsg.tags[function.MANAGED_NSG_TAG_KEY], "v1")
            for k in nsg.tags:
                self.assertFalse(str(k).lower().startswith(("microsoft", "azure", "windows")))
            nsg_created = function.managed_nsg("eastus", "22")
            for k in nsg_created["tags"]:
                self.assertFalse(str(k).lower().startswith(("microsoft", "azure", "windows")))
            nsg.network_interfaces.append(ref)
            with self.assertRaises(RuntimeError):
                function.update_vm_nsg_ports("s", object(), "test", "name", "443")
            groups.begin_create_or_update.assert_called_once()


    def test_retry_after_blocks_subsequent_calls(self):
        gate = app_module.pacing.RequestGate()
        send = MagicMock(return_value=SimpleNamespace(status_code=429, headers={"Retry-After": "180"}))
        with patch.object(app_module.pacing.time, "monotonic", return_value=100):
            gate.send(send)
            with self.assertRaises(app_module.pacing.CloudBusy):
                gate.send(send)
        self.assertEqual(gate.resume_at, 280)
        send.assert_called_once()

        # Domain isolation: a 429 on billing gate must NOT block management or retail gates
        orig_billing_resume = app_module.pacing.billing.resume_at
        orig_mgmt_resume = app_module.pacing.management.resume_at
        try:
            app_module.pacing.billing.resume_at = app_module.pacing.time.monotonic() + 120
            ok_mgmt = MagicMock(return_value=SimpleNamespace(status_code=200, headers={}))
            res = app_module.pacing.management.send(ok_mgmt)
            self.assertEqual(res.status_code, 200)
        finally:
            app_module.pacing.billing.resume_at = orig_billing_resume
            app_module.pacing.management.resume_at = orig_mgmt_resume

    def test_regional_compute_and_allocated_stop(self):
        sku = "Standard_B1s"
        vms = [
            {"size": sku, "location": "eastus", "power_state": "已停止"},
            {"size": sku, "location": "eastasia", "power_state": "运行中"},
            {"size": sku, "location": "eastasia", "power_state": "已停止并释放"},
        ]
        with patch.object(planner, "fetch_retail_vm_prices", side_effect=[
            {sku: 0.01}, {sku: 0.02},
        ]) as lookup:
            regional = planner.regional_prices(vms)
        self.assertEqual(lookup.call_count, 2)
        result = planner.analyze_subscription_cost(vms, {}, {"enable_free_tier": False}, regional=regional)
        self.assertEqual(result["compute_monthly"], 21.9)
        self.assertEqual(result["running_vm_count"], 1)
        self.assertEqual([v["effective_hours"] for v in result["vm_breakdown"]], [730, 730, 0])

    def test_independent_skus_and_expiring_benefits(self):
        now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        plan = dict(planner.DEFAULT_PLAN_SETTINGS, free_until="2026-11-01", reset_date="2026-12-01")
        vms = [{"size": sku, "power_state": "运行中"} for sku in planner.SKU_CATALOG]
        result = planner.analyze_subscription_cost(vms, {}, plan, now=now)
        self.assertEqual(result["free_hours_used"], 2190)
        self.assertEqual(result["compute_monthly"], 0)
        self.assertLess(result["projected_at_reset"], 100)
        expired = planner.analyze_subscription_cost(vms, {}, plan, now=now + timedelta(days=1))
        self.assertEqual(expired["free_hours_used"], 0)
        self.assertGreater(expired["compute_monthly"], 0)

    def test_single_b1s_within_free_pool_only_bills_ip(self):
        now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        plan = {
            **planner.DEFAULT_PLAN_SETTINGS,
            "free_until": "2026-12-01",
            "balance_confirmed": True,
            "credit_balance": 100.0,
            "balance_updated_at": now,
            "reset_date": "2026-12-01",
        }
        vms = [{"name": "vm1", "location": "eastasia", "size": "Standard_B1s", "power_state": "运行中", "public_ips": ["198.51.100.14"]}]
        inv = {
            "disks": [{"name": "d1", "size": 64, "attached": True}],
            "ips": [{"name": "ip1", "attached": True}],
            "ai": [],
            "errors": [],
        }
        res = planner.analyze_subscription_cost(vms, inv, plan, now=now)
        self.assertEqual(res["compute_monthly"], 0.0)
        self.assertEqual(res["disk_monthly"], 0.0)
        self.assertEqual(res["ip_monthly"], 3.65)
        self.assertEqual(res["excess_hours"], 0.0)
        self.assertEqual(res["verdict"], "safe")
        self.assertEqual(res["verdict_badge"], "达标")
        self.assertIsNone(res["depletion_date"])

    def test_tight_when_projected_at_reset_below_safety_reserve(self):
        now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        plan = {
            **planner.DEFAULT_PLAN_SETTINGS,
            "credit_balance": 7.0,
            "safety_reserve": 5.0,
            "balance_updated_at": now,
            "reset_date": "2026-12-01",
        }
        vms = [{"name": "vm1", "location": "eastasia", "size": "Standard_B1s", "power_state": "运行中", "public_ips": ["198.51.100.14"]}]
        inv = {"disks": [{"name": "d1", "size": 64, "attached": True}], "ips": [{"name": "ip1", "attached": True}], "ai": [], "errors": []}
        res = planner.analyze_subscription_cost(vms, inv, plan, now=now)
        self.assertEqual(res["verdict"], "tight")
        self.assertEqual(res["verdict_badge"], "临界安全线")

    def test_two_b1s_exceed_750h_free_pool_and_bill_excess(self):
        now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        plan = {
            **planner.DEFAULT_PLAN_SETTINGS,
            "credit_balance": 20.0,
            "balance_updated_at": now,
            "reset_date": "2027-06-01",
        }
        vms = [
            {"name": "vm1", "location": "eastasia", "size": "Standard_B1s", "power_state": "运行中", "public_ips": ["198.51.100.14"]},
            {"name": "vm2", "location": "eastasia", "size": "Standard_B1s", "power_state": "运行中", "public_ips": ["198.51.100.15"]},
        ]
        inv = {
            "disks": [{"name": "d1", "size": 64, "attached": True}, {"name": "d2", "size": 64, "attached": True}],
            "ips": [{"name": "ip1", "attached": True}, {"name": "ip2", "attached": True}],
            "ai": [],
            "errors": [],
        }
        res = planner.analyze_subscription_cost(vms, inv, plan, now=now)
        self.assertEqual(res["free_hours_used"], 750.0)
        self.assertEqual(res["excess_hours"], 710.0)
        self.assertGreater(res["compute_monthly"], 0.0)
        self.assertEqual(res["ip_monthly"], 7.3)
        self.assertEqual(res["verdict"], "danger")
        self.assertTrue(any("750h" in w for w in res["warnings"]))

    def test_deallocated_vm_still_bills_ip_and_unattached_resources_warn(self):
        now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        plan = {**planner.DEFAULT_PLAN_SETTINGS, "credit_balance": 100.0, "balance_updated_at": now}
        vms = [{"name": "vm1", "location": "eastasia", "size": "Standard_B1s", "power_state": "已停止并释放", "public_ips": ["198.51.100.14"]}]
        inv = {
            "disks": [{"name": "d1", "size": 64, "attached": True}, {"name": "orphan-d", "size": 64, "attached": False}],
            "ips": [{"name": "ip1", "attached": True}, {"name": "orphan-ip", "attached": False}],
            "ai": [],
            "errors": [],
        }
        res = planner.analyze_subscription_cost(vms, inv, plan, now=now)
        self.assertEqual(res["compute_monthly"], 0.0)
        self.assertEqual(res["ip_monthly"], 7.3)
        self.assertEqual(res["unattached_ip_count"], 1)
        self.assertEqual(res["unattached_disk_count"], 1)
        self.assertGreaterEqual(len(res["warnings"]), 3)


class AzureAuthAndFleetTests(unittest.TestCase):
    def test_task_snapshot_conflicts_and_encrypted_details(self):
        record = app_module.Credential(account="demo", subscription_id="one", client_id="c", tenant_id="t")
        record.set_client_secret("test")
        app_module.db.session.add(record)
        app_module.db.session.commit()
        operation = MagicMock()
        with patch.object(app_module.task_executor, "submit") as submit:
            task = app_module.queue_operation(record, "更换 IP", "Group/VM", operation, ())
            with self.assertRaises(app_module.pacing.CloudBusy):
                app_module.queue_operation(record, "删除资源组", "group", operation, ())
            with self.assertRaises(app_module.pacing.CloudBusy):
                app_module.ensure_account_idle(record.id)
            record.subscription_id = "two"
            app_module.db.session.commit()
            runner, *args = submit.call_args.args
            runner(*args)
            app_module.db.session.expire_all()
            operation.assert_not_called()
            log = app_module.OperationLog.query.get(task)
            self.assertEqual(log.status, "失败")
            self.assertIn("账户绑定已变更", log.detail)
            self.assertTrue(app_module.credential_cipher.is_encrypted(log._detail))

    def test_stale_vm_form_and_invalid_batch_are_rejected(self):
        token = self.login()
        record = app_module.Credential(account="test", subscription_id="current", client_id="c", tenant_id="t")
        record.set_client_secret("test")
        app_module.db.session.add(record)
        app_module.db.session.commit()
        with patch.object(app_module, "queue_operation") as queue:
            res = self.client.post(f"/account/{record.id}/vm/delete",
                                   data=dict(csrf_token=token, resource_group="test", vm_name="test",
                                             expected_subscription="stale"))
            self.assertEqual(res.status_code, 409)
            self.assertEqual(self.client.post("/vm/create", data=dict(csrf_token=token, credential_id="999")).status_code, 400)
            queue.assert_not_called()
        with patch.object(app_module, "build_vm_names") as names:
            _, errors = app_module.vm_form_data({"count": "1000000000"})
            self.assertTrue(errors)
            names.assert_not_called()

    def test_refresh_keeps_bill_and_credit_independent(self):
        self.login()
        record = app_module.Credential(account="test", subscription_id="current", client_id="c", tenant_id="t")
        record.set_client_secret("test")
        app_module.db.session.add(record)
        app_module.db.session.commit()
        plan = app_module.get_or_create_plan(record.id)
        plan.credit_balance = 47
        plan.balance_confirmed = True
        app_module.db.session.commit()
        with patch.object(app_module, "get_cached_vm_list", return_value=[]), \
             patch.object(app_module, "get_cached_inventory", return_value={"ips": [], "disks": []}), \
             patch.object(app_module, "cached_cost_overview", return_value={"month_to_date": 8, "currency": "EUR",
                          "fetched_at": datetime(2020, 1, 5, tzinfo=timezone.utc)}), \
             patch.object(app_module, "get_cached_cost_overview") as live_bill, \
             patch.object(azure_auth, "discover_education_grant") as grant:
            data = self.client.get(f"/planner/data?credential_id={record.id}&refresh=1").json["accounts"][0]
            self.assertEqual(data["analysis"]["estimated_remaining"], 47)
            self.assertEqual(data["cost_actual"]["currency"], "EUR")
            self.assertFalse(data["cost_actual"]["current_month"])
            live_bill.assert_not_called()
            grant.assert_not_called()

    def test_plan_settings_preserve_balance_timestamp_and_expiry(self):
        token = self.login()
        record = app_module.Credential(account="test", subscription_id="current", client_id="c", tenant_id="t")
        record.set_client_secret("test")
        app_module.db.session.add(record)
        app_module.db.session.commit()
        url = f"/account/{record.id}/plan"
        headers = {"X-CSRFToken": token}
        plan = app_module.get_or_create_plan(record.id)
        self.assertFalse(plan.balance_confirmed)
        self.client.post(url, headers=headers, json=dict(credit_balance=88, recalibrate=True, reset_date="2027-10-01"))
        then = plan.balance_updated_at
        self.client.post(url, headers=headers, json=dict(safety_reserve=9))
        app_module.db.session.refresh(plan)
        self.assertEqual(plan.balance_updated_at, then)
        self.assertTrue(plan.balance_confirmed)
        self.assertEqual(plan.credit_balance, 88)
        self.assertEqual(plan.reset_date, "2027-10-01")
        self.assertFalse(plan.free_until)

    def test_simulation_bounds_and_private_cache(self):
        token = self.login()
        record = app_module.Credential(account="demo", subscription_id="one", client_id="c", tenant_id="t")
        record.set_client_secret("test")
        app_module.db.session.add(record)
        app_module.db.session.commit()
        res = self.client.post("/planner/simulate", headers={"X-CSRFToken": token},
                               json={"credential_id": record.id, "simulated_items": [{"count": 100000}]})
        self.assertEqual(res.status_code, 400)
        self.assertIn("no-store", res.headers["Cache-Control"])


    def test_cache_only_reads_and_removed_ai_routes(self):
        token = self.login()
        cred = app_module.Credential(account="Test", client_id="client", tenant_id="tenant", subscription_id="sub")
        cred.set_client_secret("fixture")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        root = f"/account/{cred.id}"
        with patch.object(app_module, "azure_credential") as auth:
            self.assertFalse(self.client.get(root + "/vms/data?cached=1").json["cached"])
            self.assertFalse(self.client.get(root + "/inventory?cached=1").json["cached"])
            auth.assert_not_called()

        self.assertEqual(self.client.get("/ai").status_code, 404)
        self.assertEqual(self.client.get(root + "/ai").status_code, 404)
        self.assertNotIn("AI API", self.client.get("/fleet").get_data(as_text=True))

        # planner_simulate must degrade gracefully instead of returning 502 when inventory lookup fails
        with patch.object(app_module, "get_cached_vm_list", side_effect=RuntimeError("boom")):
            sim_fallback = self.client.post(
                "/planner/simulate",
                headers={"X-CSRFToken": token},
                json={
                    "credential_id": cred.id,
                    "location": "eastus",
                    "fetch_live_prices": False,
                    "load_inventory": True,
                    "simulated_items": [{"sku": "Standard_B2ats_v2", "count": 1, "disk_gb": 64, "with_public_ip": False}],
                },
            )
        self.assertEqual(sim_fallback.status_code, 200)
        self.assertTrue(any("尚未完整同步" in w for w in sim_fallback.json["projected"]["warnings"]))
    def setUp(self):
        # Fake subscription IDs must never trigger SDK requests to Microsoft.
        offline = patch("socket.socket.connect", side_effect=OSError("offline unit test"))
        offline.start()
        self.addCleanup(offline.stop)
        app_module.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
        app_module.vm_cache.clear()
        app_module.inventory_cache.clear()
        app_module.region_availability_cache.clear()
        self.context = app_module.app.app_context()
        self.context.push()
        app_module.db.drop_all()
        app_module.db.create_all()
        user = app_module.User(username="admin")
        user.set_password("password")
        app_module.db.session.add(user)
        app_module.db.session.commit()
        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.db.session.remove()
        app_module.db.drop_all()
        self.context.pop()

    def login(self):
        self.client.get("/login")
        with self.client.session_transaction() as sess:
            pre_token = sess["_csrf_token"]
        res = self.client.post("/login", data={"csrf_token": pre_token, "username": "admin", "password": "password"})
        if res.status_code == 302:
            self.client.get(res.headers["Location"])
        with self.client.session_transaction() as sess:
            return sess["_csrf_token"]

    def test_msal_cache_credential_raises_on_empty_cache(self):
        cred = azure_auth.MsalCacheCredential("common", azure_auth.AZURE_CLI_CLIENT_ID, "{}")
        with self.assertRaises(ClientAuthenticationError):
            cred.get_token("https://management.azure.com/.default")

    def test_azure_login_import_creates_device_token_account_and_plan(self):
        token = self.login()
        flow_id = "flow-test-123"
        with self.client.session_transaction() as state:
            state["azure_flows"] = [flow_id]
        with azure_auth._device_flows_lock:
            azure_auth._device_flows[flow_id] = {
                "flow_id": flow_id,
                "created_at": 10**12,
                "status": "completed",
                "user_code": "ABCD1234",
                "verification_uri": "https://microsoft.com/devicelogin",
                "error": None,
                "account_label": "student@example.com",
                "subscriptions": [{
                    "subscription_id": "11111111-1111-1111-1111-111111111111",
                    "display_name": "Azure for Students",
                    "tenant_id": "22222222-2222-2222-2222-222222222222",
                    "state": "Enabled",
                    "quota_id": "AzureForStudents_2018-01-01",
                    "is_student": True,
                }],
                "grant_info": {"subscription_id": "11111111-1111-1111-1111-111111111111", "currency": "USD", "remaining_amount": 95.5, "allocated_amount": 100, "expiration_date": "2027-10-01"},
                "cache_json": '{"AccessToken":{}}',
            }
        try:
            res = self.client.post(
                "/account/azure-login/import",
                headers={"X-CSRFToken": token},
                json={"flow_id": flow_id, "subscriptions": [{"subscription_id": "11111111-1111-1111-1111-111111111111", "account": "我的学生号"}]},
            )
            self.assertEqual(res.status_code, 200)
            cred = app_module.Credential.query.filter_by(subscription_id="11111111-1111-1111-1111-111111111111").first()
            self.assertIsNotNone(cred)
            self.assertEqual(cred.auth_type, "device_token")
            self.assertEqual(cred.account, "我的学生号")
            plan = app_module.SubscriptionPlan.query.filter_by(credential_id=cred.id).first()
            self.assertIsNotNone(plan)
            self.assertEqual(plan.credit_balance, 95.5)
            self.assertEqual(plan.reset_date, "2027-10-01")
        finally:
            with azure_auth._device_flows_lock:
                azure_auth._device_flows.pop(flow_id, None)

    def test_planner_save_and_simulate_and_region_check(self):
        token = self.login()
        cred = app_module.Credential(
            account="StudentSub",
            client_id="11111111-1111-1111-1111-111111111111",
            tenant_id="22222222-2222-2222-2222-222222222222",
            subscription_id="33333333-3333-3333-3333-333333333333",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        save_res = self.client.post(
            f"/account/{cred.id}/plan",
            headers={"X-CSRFToken": token},
            json={"credit_balance": 80.0, "reset_date": "2027-01-15", "free_compute_hours": 750},
        )
        self.assertEqual(save_res.status_code, 200)

        sim_res = self.client.post(
            "/planner/simulate",
            headers={"X-CSRFToken": token},
            json={
                "credential_id": cred.id,
                "location": "eastasia",
                "fetch_live_prices": False,
                "simulated_items": [{"sku": "Standard_B2ats_v2", "count": 1, "disk_gb": 64, "disk_type": "Premium_LRS", "with_public_ip": False, "hours_per_day": 24}],
            },
        )
        self.assertEqual(sim_res.status_code, 200)
        self.assertEqual(sim_res.json["projected"]["ip_monthly"], 0.0)
        self.assertEqual(sim_res.json["projected"]["disk_monthly"], 0.0)
        self.assertEqual(sim_res.json["projected"]["compute_monthly"], 0.0)

        # Standard HDD S6 is NOT in student P6 64G free disk quota and must show paid disk cost
        s6_sim = self.client.post(
            "/planner/simulate",
            headers={"X-CSRFToken": token},
            json={
                "credential_id": cred.id,
                "location": "eastasia",
                "fetch_live_prices": False,
                "simulated_items": [{"sku": "Standard_B2ats_v2", "count": 1, "disk_gb": 64, "disk_type": "Standard_LRS", "with_public_ip": False, "hours_per_day": 24}],
            },
        )
        self.assertEqual(s6_sim.status_code, 200)
        self.assertGreater(s6_sim.json["projected"]["disk_monthly"], 0.0)

        mock_avail = {
            "location": "eastasia",
            "quotas": [{"name": "cores", "label": "Total Regional vCPUs", "current": 1, "limit": 4, "remaining": 3}],
            "skus": {
                "Standard_B1s": {"name": "Standard_B1s", "vcpus": 1, "memory_gb": 1.0, "arch": "x64", "available": False, "reason": "当前订阅不可用"},
                "Standard_B2ats_v2": {"name": "Standard_B2ats_v2", "vcpus": 2, "memory_gb": 1.0, "arch": "x64", "available": True, "reason": "可用"},
                "Standard_D2as_v5": {"name": "Standard_D2as_v5", "vcpus": 2, "memory_gb": 8.0, "arch": "x64", "available": True, "reason": "可用"},
                "Standard_B2s": {"name": "Standard_B2s", "vcpus": 2, "memory_gb": 4.0, "arch": "x64", "available": True, "reason": "可用"},
            },
        }
        with patch.object(app_module.function, "create_credential_object"), \
             patch.object(app_module.function, "get_region_availability", return_value=mock_avail), \
             patch.object(app_module.planner, "fetch_retail_vm_prices", return_value={"Standard_B2ats_v2": 0.0108}), \
             patch.object(app_module.planner, "fetch_spot_region_prices", return_value={"Standard_D2as_v5": 0.011}), \
             patch.object(app_module.planner, "fetch_cheap_region_prices", return_value={"Standard_B2s": 0.048}):
            chk = self.client.get(f"/account/{cred.id}/region-check?location=eastasia")
        self.assertEqual(chk.status_code, 200)
        skus_by_name = {s["name"]: s for s in chk.json["skus"]}
        self.assertFalse(skus_by_name["Standard_B1s"]["available"])
        self.assertTrue(skus_by_name["Standard_B2ats_v2"]["available"])
        # Low-ROI paid B-series must NOT clutter primary free-pool catalog
        self.assertNotIn("Standard_B2s", skus_by_name)
        self.assertIn("Standard_D2as_v5", [s["name"] for s in chk.json["spot_bargains"]])
        self.assertIn("Standard_B2s", [s["name"] for s in chk.json["other_skus"]])

        panel_res = self.client.get("/vm/create")
        self.assertEqual(panel_res.status_code, 200)
        panel_html = panel_res.get_data(as_text=True)
        self.assertIn("开机面板", panel_html)
        self.assertIn("Spot 抢占式专场", panel_html)
        self.assertIn("with_public_ip_present", panel_html)
        self.assertIn("Debian_13_X64", panel_html)
        self.assertIn("Debian_13_ARM64", panel_html)
        self.assertNotIn("Debian_12_X64", panel_html)
        self.assertIn("os-group-linux", panel_html)
        self.assertIn("os-group-windows", panel_html)

        # Unchecking Public IPv4 in browser form must pass with_public_ip=False
        values, errs = app_module.vm_form_data({
            "tag": "vm-noip",
            "location": "eastasia",
            "size": "Standard_B2ats_v2",
            "count": "1",
            "os": "Debian_13_X64",
            "disk": "64",
            "disk_type": "Premium_LRS",
            "with_public_ip_present": "1",
        })
        self.assertFalse(errs)
        self.assertFalse(values["with_public_ip"])

        # Strict backend x64/arm64 architecture mismatch check (even for non-catalog SKUs)
        _, arch_errs = app_module.vm_form_data({
            "tag": "vm-badarch",
            "location": "eastasia",
            "size": "Standard_D2as_v5",
            "count": "1",
            "os": "Debian_13_ARM64",
            "disk": "64",
            "disk_type": "Premium_LRS",
        })
        self.assertTrue(any("架构不兼容" in e for e in arch_errs))

        _, inferred_arm_errs = app_module.vm_form_data({
            "tag": "vm-armp",
            "location": "eastasia",
            "size": "Standard_D2pds_v5",
            "count": "1",
            "os": "Debian_13_X64",
            "disk": "64",
            "disk_type": "Premium_LRS",
        })
        self.assertTrue(any("架构不兼容" in e for e in inferred_arm_errs))

    def test_fleet_safe_next_redirect_and_orphan_delete_guard(self):
        token = self.login()
        cred = app_module.Credential(
            account="StudentSub",
            client_id="11111111-1111-1111-1111-111111111111",
            tenant_id="22222222-2222-2222-2222-222222222222",
            subscription_id="33333333-3333-3333-3333-333333333333",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        with patch.object(app_module, "queue_operation", return_value=42):
            res_ok = self.client.post(
                f"/account/{cred.id}/vm/start",
                data={"csrf_token": token, "resource_group": "rg1", "vm_name": "vm1", "next": "/fleet", "expected_subscription": cred.subscription_id},
            )
            self.assertEqual(res_ok.headers["Location"], f"/fleet#fleet-sub-{cred.id}")
            with self.client.session_transaction() as state:
                self.assertEqual(state["fleet_operation"], 42)

            res_bad = self.client.post(
                f"/account/{cred.id}/vm/start",
                data={"csrf_token": token, "resource_group": "rg1", "vm_name": "vm1", "next": "//evil.example", "expected_subscription": cred.subscription_id},
            )
            self.assertNotEqual(res_bad.headers["Location"], "//evil.example")

        # Safety check: attached IP cannot be deleted by delete_unattached_ip
        fake_net = MagicMock()
        fake_net.public_ip_addresses.get.return_value = SimpleNamespace(ip_configuration=object(), nat_gateway=None)
        with patch.object(fleet, "NetworkManagementClient", return_value=fake_net):
            with self.assertRaises(RuntimeError):
                fleet.delete_unattached_ip("sub", object(), "rg1", "ip1")
            fake_net.public_ip_addresses.begin_delete.assert_not_called()

    def test_create_vm_without_public_ip(self):
        compute_client = MagicMock()
        network_client = MagicMock()
        for ops in (network_client.virtual_networks, network_client.subnets, network_client.network_security_groups, network_client.network_interfaces):
            ops.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="res-id")
        compute_client.virtual_machines.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="vm-id")
        with patch.object(function, "ComputeManagementClient", return_value=compute_client), \
             patch.object(function, "NetworkManagementClient", return_value=network_client):
            function.create_or_update_vm(
                "sub", object(), "vm1", "eastasia", "u", "Pass123!@#",
                "Standard_D2ls_v5", "Debian_12_X64", "", 64, with_public_ip=False, disk_type="StandardSSD_LRS",
            )
        network_client.public_ip_addresses.begin_create_or_update.assert_not_called()

        # Quota exhaustion (0 remaining vCPUs or 0 family quota) must mark SKUs unavailable in get_region_availability
        fake_compute = MagicMock()
        fake_compute.usage.list.return_value = [
            SimpleNamespace(name=SimpleNamespace(value="cores", localized_value="Total Regional vCPUs"), current_value=4, limit=4),
            SimpleNamespace(name=SimpleNamespace(value="standardBSFamily", localized_value="Standard BS Family vCPUs"), current_value=0, limit=0),
        ]
        fake_compute.resource_skus.list.return_value = [
            SimpleNamespace(
                resource_type="virtualMachines",
                name="Standard_B2ats_v2",
                family="standardBSFamily",
                capabilities=[SimpleNamespace(name="vCPUs", value="2"), SimpleNamespace(name="MemoryGB", value="1"), SimpleNamespace(name="CpuArchitectureType", value="x64")],
                restrictions=[],
                location_info=[],
            ),
            SimpleNamespace(
                resource_type="virtualMachines",
                name="Standard_D2as_v5",
                family="standardDASv5Family",
                capabilities=[SimpleNamespace(name="vCPUs", value="2"), SimpleNamespace(name="MemoryGB", value="8"), SimpleNamespace(name="CpuArchitectureType", value="x64")],
                restrictions=[],
                location_info=[],
            ),
        ]
        with patch.object(function, "ComputeManagementClient", return_value=fake_compute):
            norway = function.get_region_availability("sub", object(), "norwayeast")
        self.assertFalse(norway["skus"]["Standard_B2ats_v2"]["available"])
        self.assertFalse(norway["skus"]["Standard_D2as_v5"]["available"])
        self.assertIn("总vCPU不足", norway["skus"]["Standard_B2ats_v2"]["reason"])

        # Dual-stack IPv6 + no public IPv4 should build free IPv6 without creating billable IPv4
        compute_client.reset_mock()
        network_client.reset_mock()
        with patch.object(function, "ComputeManagementClient", return_value=compute_client), \
             patch.object(function, "NetworkManagementClient", return_value=network_client):
            function.create_or_update_vm(
                "sub", object(), "vm-v6", "eastus2", "u", "Pass123!@#",
                "Standard_B2ats_v2", "Debian_12_X64", "", 64,
                with_public_ip=False, disk_type="Premium_LRS", with_ipv6=True,
            )
        network_client.public_ip_addresses.begin_create_or_update.assert_called_once()
        pip_params = network_client.public_ip_addresses.begin_create_or_update.call_args.args[2]
        self.assertEqual(pip_params["public_ip_address_version"], "IPv6")
        nic_params = network_client.network_interfaces.begin_create_or_update.call_args.args[2]
        self.assertEqual(len(nic_params["ip_configurations"]), 2)
        self.assertEqual(nic_params["ip_configurations"][1]["private_ip_address_version"], "IPv6")

        # IPv6 public IPs must NOT be billed $3.65/mo in planner
        v6_cost = planner.analyze_subscription_cost(
            [{"name": "vm-v6", "location": "eastus2", "size": "Standard_B2ats_v2", "power_state": "运行中", "public_ips": ["2603:1020::1"]}],
            {"disks": [{"name": "d1", "size": 64, "attached": True}], "ips": [{"name": "ipv6-1", "address": "2603:1020::1", "version": "IPv6", "attached": True}], "ai": [], "errors": []},
            {**planner.DEFAULT_PLAN_SETTINGS, "credit_balance": 100.0},
        )
        self.assertEqual(v6_cost["ip_monthly"], 0.0)
        self.assertEqual(v6_cost["monthly_burn"], 0.0)

        # NSG port parsing, rule generation, VM creation nsg_ports, and live update_vm_nsg_ports
        self.assertIsNone(function.parse_nsg_ports("all"))
        self.assertEqual(function.parse_nsg_ports("22, 80 443, 8000-9000"), ["22", "80", "443", "8000-9000"])
        with self.assertRaises(ValueError):
            function.parse_nsg_ports("99999")
        custom_rules = function.build_nsg_security_rules("22,443")
        self.assertEqual([r["destination_port_range"] for r in custom_rules if r["direction"] == "Inbound"], ["22", "443"])

        compute_nsg = MagicMock()
        net_nsg = MagicMock()
        compute_nsg.virtual_machines.get.return_value = SimpleNamespace(
            location="eastus2",
            network_profile=SimpleNamespace(network_interfaces=[SimpleNamespace(id="/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Network/networkInterfaces/nic1", primary=True)]),
        )
        net_nsg.network_interfaces.get.return_value = SimpleNamespace(location="eastus2", network_security_group=None)
        net_nsg.network_security_groups.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Network/networkSecurityGroups/nsg-vm1")
        with patch.object(function, "ComputeManagementClient", return_value=compute_nsg), \
             patch.object(function, "NetworkManagementClient", return_value=net_nsg):
            nsg_msg = function.update_vm_nsg_ports("sub", object(), "rg1", "vm1", "22,80,443")
        self.assertIn("22, 80, 443", nsg_msg)
        net_nsg.network_interfaces.begin_create_or_update.assert_called_once()

        # Verify /account/<id>/vm/nsg route queueing
        self.login()
        c_nsg = app_module.Credential(
            account="NsgSub", client_id="11111111-1111-1111-1111-111111111111",
            tenant_id="22222222-2222-2222-2222-222222222222", subscription_id="33333333-3333-3333-3333-333333333333",
        )
        c_nsg.set_client_secret("sec")
        app_module.db.session.add(c_nsg)
        app_module.db.session.commit()
        with self.client.session_transaction() as sess:
            nsg_tok = sess["_csrf_token"]
        with patch.object(app_module, "queue_operation") as q_op:
            nsg_post = self.client.post(
                f"/account/{c_nsg.id}/vm/nsg",
                data={"csrf_token": nsg_tok, "resource_group": "rg1", "vm_name": "vm1", "nsg_mode": "custom", "nsg_ports": "22,80,443", "expected_subscription": c_nsg.subscription_id},
            )
            self.assertEqual(nsg_post.status_code, 302)
            q_op.assert_called_once()
            self.assertEqual(q_op.call_args.args[4], ("rg1", "vm1", "22,80,443"))

    def test_discover_education_grant_fetches_mca_balance_summary(self):
        fake_cred = MagicMock()
        fake_cred.get_token.return_value = SimpleNamespace(token="tok")
        grant_resp = MagicMock(status_code=200)
        grant_resp.json.return_value = {
            "value": [{
                "id": "/providers/Microsoft.Billing/billingAccounts/ba-1/billingProfiles/bp-1/providers/Microsoft.Education/grants/default",
                "properties": {
                    "effectiveDate": "2026-10-07T11:54:31Z",
                    "expirationDate": "2027-10-07T11:54:31Z",
                    "offerCap": {"value": 100.0, "currency": "usd"},
                    "status": "Active",
                },
            }]
        }
        bal_resp = MagicMock(status_code=200)
        bal_resp.json.return_value = {
            "properties": {
                "balanceSummary": {
                    "estimatedBalance": {"currency": "USD", "value": 93.18},
                    "currentBalance": {"currency": "USD", "value": 96.3},
                }
            }
        }
        with patch.object(azure_auth.requests, "get", side_effect=[grant_resp, bal_resp]):
            res = azure_auth.discover_education_grant(fake_cred)
        self.assertTrue(res["ok"])
        self.assertEqual(res["remaining_amount"], 93.18)
        self.assertEqual(res["allocated_amount"], 100.0)
        self.assertEqual(res["expiration_date"], "2027-10-07")

    def test_discover_allowed_locations_and_form_restriction_and_consumption_fallback(self):
        fake_cred = MagicMock()
        fake_cred.get_token.return_value = SimpleNamespace(token="tok")
        policy_resp = MagicMock(status_code=200)
        policy_resp.json.return_value = {
            "value": [{
                "properties": {
                    "parameters": {
                        "listOfAllowedLocations": {
                            "value": ["denmarkeast", "swedencentral", "francecentral", "norwayeast", "belgiumcentral"]
                        }
                    }
                }
            }]
        }
        with patch.object(azure_auth.requests, "get", return_value=policy_resp):
            locs = azure_auth.discover_allowed_locations("sub-id", fake_cred)
        self.assertEqual(locs, ["denmarkeast", "swedencentral", "francecentral", "norwayeast", "belgiumcentral"])

        _, errors = app_module.vm_form_data(
            {"tag": "demo1", "location": "eastasia", "size": "Standard_B2ats_v2", "count": "1", "os": "Debian_12_X64", "disk": "64"},
            allowed_locations=locs,
        )
        self.assertTrue(any("5 个区域" in e for e in errors))

        today_month = datetime.now(timezone.utc).strftime("%Y-%m")
        usage_resp = MagicMock(status_code=200)
        usage_resp.json.return_value = {
            "value": [{
                "properties": {
                    "date": f"{today_month}-15T00:00:00Z",
                    "costInBillingCurrency": 3.12,
                    "billingCurrencyCode": "USD",
                    "meterCategory": "Virtual Network",
                    "resourceId": "/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Network/publicIPAddresses/ip1",
                }
            }]
        }
        sess = MagicMock()
        sess.get.return_value = usage_resp
        overview = cost_management.get_consumption_usage_overview("sub-id", fake_cred, session=sess)
        self.assertAlmostEqual(overview["month_to_date"], 3.12, places=2)
        self.assertEqual(overview["services"][0]["name"], "Virtual Network")
        self.assertEqual(overview["resources"][0]["name"], "ip1")

    def test_arm_429_triggers_cooldown_and_protects_from_repeated_calls(self):
        self.login()
        cred = app_module.Credential(
            account="StudentSub",
            client_id="11111111-1111-1111-1111-111111111111",
            tenant_id="22222222-2222-2222-2222-222222222222",
            subscription_id="33333333-3333-3333-3333-333333333333",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        app_module.arm_rate_limit_cooldowns.clear()

        err_429 = app_module.HttpResponseError("Too Many Requests")
        err_429.status_code = 429
        with patch.object(app_module.function, "create_credential_object"), \
             patch.object(app_module.fleet, "inventory", side_effect=err_429) as inv_mock:
            with self.assertRaises(app_module.ErrorReferenceException):
                app_module.get_cached_inventory(cred, force_refresh=True)
            with self.assertRaises(app_module.ErrorReferenceException):
                app_module.get_cached_inventory(cred, force_refresh=True)
        self.assertEqual(inv_mock.call_count, 1)
        app_module.arm_rate_limit_cooldowns.clear()

    def test_sqlite_vps_cache_and_rate_gate_survive_memory_clear(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp_dir:
            gate_db = str(Path(tmp_dir) / "vps_gate.db")
            app_module.pacing.configure_sqlite(gate_db)
            try:
                gate1 = app_module.pacing.RequestGate(spacing=0.0, name="billing")
                send_429 = MagicMock(return_value=SimpleNamespace(status_code=429, headers={"Retry-After": "90"}))
                gate1.send(send_429)
                # Fresh worker gate pointing to same SQLite file sees cooldown without calling Azure again
                gate2 = app_module.pacing.RequestGate(spacing=0.0, name="billing")
                with self.assertRaises(app_module.pacing.CloudBusy):
                    gate2.send(send_429)
                send_429.assert_called_once()
            finally:
                app_module.pacing.configure_sqlite(None)

        self.login()
        cred = app_module.Credential(
            account="VpsSub", client_id="11111111-1111-1111-1111-111111111111",
            tenant_id="22222222-2222-2222-2222-222222222222", subscription_id="33333333-3333-3333-3333-333333333333",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        sample_vms = [{"name": "vps1", "location": "eastus2", "size": "Standard_B2ats_v2", "power_state": "运行中", "public_ips": []}]
        sample_inv = {"disks": [{"name": "d1", "size": 64, "attached": True}], "ips": [], "ai": [], "errors": []}
        sample_reg = {"location": "eastus2", "quotas": [], "skus": {"Standard_B2ats_v2": {"available": True}}}
        with patch.object(app_module.function, "create_credential_object"), \
             patch.object(app_module.function, "list_vms", return_value=sample_vms) as vm_mock, \
             patch.object(app_module.fleet, "inventory", return_value=sample_inv) as inv_mock, \
             patch.object(app_module.function, "get_region_availability", return_value=sample_reg) as reg_mock:
            app_module.get_cached_vm_list(cred, 1)
            app_module.get_cached_inventory(cred)
            app_module.get_cached_region_availability(cred, "eastus2")

            # Simulate VPS restart / separate Gunicorn worker by wiping ALL in-memory dicts
            app_module.vm_cache.clear()
            app_module.inventory_cache.clear()
            app_module.region_availability_cache.clear()

            self.assertEqual(app_module.get_cached_vm_list(cred, 1), sample_vms)
            self.assertEqual(app_module.get_cached_inventory(cred), sample_inv)
            self.assertEqual(app_module.get_cached_region_availability(cred, "eastus2"), sample_reg)
            vm_mock.assert_called_once()
            inv_mock.assert_called_once()
            reg_mock.assert_called_once()

    def test_full_region_account_and_plain_quota_summary(self):
        self.login()
        cred = app_module.Credential(
            account="FullRegionSub", client_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            tenant_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", subscription_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        page = self.client.get(f"/vm/create?credential_id={cred.id}")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("全区号", html)
        self.assertIn("一键查常用区配额", html)
        self.assertIn("eastasia", html)

        sample_avail = {
            "location": "eastasia",
            "quotas": [
                {"name": "cores", "label": "Total Regional vCPUs", "current": 0, "limit": 6, "remaining": 6},
                {"name": "virtualMachines", "label": "Virtual Machines", "current": 0, "limit": 25000, "remaining": 25000},
                {"name": "standardBSFamily", "label": "Standard BS Family vCPUs", "current": 0, "limit": 4, "remaining": 4},
            ],
            "skus": {
                "Standard_B2ats_v2": {"name": "Standard_B2ats_v2", "vcpus": 2, "memory_gb": 1, "arch": "x64", "available": True, "reason": "可用"},
                "Standard_B1s": {"name": "Standard_B1s", "vcpus": 1, "memory_gb": 1, "arch": "x64", "available": True, "reason": "可用"},
            },
        }
        with patch.object(app_module.function, "create_credential_object"), \
             patch.object(app_module.function, "get_region_availability", return_value=sample_avail), \
             patch.object(app_module.planner, "fetch_cheap_region_prices", return_value={}), \
             patch.object(app_module.planner, "fetch_retail_vm_prices", return_value={}), \
             patch.object(app_module.planner, "fetch_spot_region_prices", return_value={}):
            chk = self.client.get(f"/account/{cred.id}/region-check?location=eastasia")
            self.assertEqual(chk.status_code, 200)
            qs = chk.json["quota_summary"]
            self.assertTrue(chk.json["is_full_region"])
            self.assertEqual(qs["cores_remaining"], 6)
            self.assertIn("6/6 核", qs["headline"])
            badges_joined = " | ".join(b["text"] for b in qs["badges"])
            self.assertIn("全区号", badges_joined)
            self.assertNotIn("25000", badges_joined)
            self.assertNotIn("Family vCPUs", badges_joined)

            scan = self.client.get(f"/account/{cred.id}/scan-allowed-regions")
            self.assertEqual(scan.status_code, 200)
            self.assertTrue(scan.json["is_full_region"])
            self.assertEqual([r["location"] for r in scan.json["regions"]], list(app_module.HOT_FULL_REGION_LOCATIONS))

    def test_multipage_spot_series_and_expanded_images(self):
        self.login()
        cred = app_module.Credential(
            account="SpotRichSub", client_id="12121212-1212-1212-1212-121212121212",
            tenant_id="34343434-3434-3434-3434-343434343434", subscription_id="56565656-5656-5656-5656-565656565656",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        # Verify page 4 of Retail Prices API is actually fetched (no early cutoff at 3 pages)
        app_module.planner._cheap_region_cache.clear()
        app_module.planner._spot_region_cache.clear()
        pages = [
            {"Items": [{"armSkuName": "Standard_A1_v2", "productName": "Virtual Machines", "meterName": "A1 v2", "unitOfMeasure": "1 Hour", "retailPrice": 0.03}], "NextPageLink": "https://p2"},
            {"Items": [{"armSkuName": "Standard_B2ms", "productName": "Virtual Machines", "meterName": "B2ms Spot", "unitOfMeasure": "1 Hour", "retailPrice": 0.015}], "NextPageLink": "https://p3"},
            {"Items": [{"armSkuName": "Standard_E4as_v5", "productName": "Virtual Machines", "meterName": "E4as v5", "unitOfMeasure": "1 Hour", "retailPrice": 0.25}], "NextPageLink": "https://p4"},
            {"Items": [
                {"armSkuName": "Standard_D8as_v5", "productName": "Virtual Machines", "meterName": "D8as v5 Spot", "unitOfMeasure": "1 Hour", "retailPrice": 0.06},
                {"armSkuName": "Standard_D8as_v5", "productName": "Virtual Machines", "meterName": "D8as v5", "unitOfMeasure": "1 Hour", "retailPrice": 0.38},
                {"armSkuName": "Standard_F4s_v2", "productName": "Virtual Machines", "meterName": "F4s v2 Spot", "unitOfMeasure": "1 Hour", "retailPrice": 0.035},
            ], "NextPageLink": None},
        ]
        page_iter = iter(pages)
        with patch.object(app_module.planner.pacing.retail, "send", side_effect=lambda fn, *a, **kw: SimpleNamespace(status_code=200, json=lambda: next(page_iter))):
            payg = app_module.planner.fetch_cheap_region_prices("denmarkeast", max_hourly=None)
            spot = app_module.planner.fetch_spot_region_prices("denmarkeast", max_hourly=None)
        self.assertIn("Standard_D8as_v5", spot)
        self.assertIn("Standard_F4s_v2", spot)
        self.assertIn("Standard_D8as_v5", payg)
        self.assertEqual(app_module.planner.classify_sku_series("Standard_D8as_v5"), "D")
        self.assertEqual(app_module.planner.classify_sku_series("Standard_F4s_v2"), "F")

        # Validate expanded Windows images & 128G minimum disk guard + 3389 NSG port
        vals_small, errs_small = app_module.vm_form_data({
            "tag": "win25node1", "location": "eastasia", "size": "Standard_D4as_v5", "count": "1",
            "os": "WinData_2025_Small", "disk": "64", "nsg_mode": "common", "use_spot": "1",
        })
        self.assertEqual(errs_small, [])
        self.assertEqual(vals_small["resolved_nsg_ports"], "3389,80,443")

        _, errs_win_full = app_module.vm_form_data({
            "tag": "win11big", "location": "eastasia", "size": "Standard_D8as_v5", "count": "1",
            "os": "Win11_24H2_Ent", "disk": "64", "use_spot": "1",
        })
        self.assertTrue(any("128 GB" in e for e in errs_win_full))

        vals_win_ok, errs_win_ok = app_module.vm_form_data({
            "tag": "win11big", "location": "eastasia", "size": "Standard_D8as_v5", "count": "1",
            "os": "Win11_24H2_Ent", "disk": "128", "use_spot": "1",
        })
        self.assertEqual(errs_win_ok, [])

        # Simulate a 6-core student region: 8C must be rejected as unavailable while 4C reports family_remaining
        usage_rows = [
            SimpleNamespace(name=SimpleNamespace(value="cores", localized_value="Total Regional vCPUs"), current_value=0, limit=6),
            SimpleNamespace(name=SimpleNamespace(value="standardDASv5Family", localized_value="Standard DASv5 Family"), current_value=0, limit=6),
        ]
        sku_8c = SimpleNamespace(
            resource_type="virtualMachines", name="Standard_D8as_v5", family="standardDASv5Family",
            capabilities=[SimpleNamespace(name="vCPUs", value="8"), SimpleNamespace(name="MemoryGB", value="32"), SimpleNamespace(name="CpuArchitectureType", value="x64")],
            location_info=[], restrictions=[],
        )
        sku_4c = SimpleNamespace(
            resource_type="virtualMachines", name="Standard_D4as_v5", family="standardDASv5Family",
            capabilities=[SimpleNamespace(name="vCPUs", value="4"), SimpleNamespace(name="MemoryGB", value="16"), SimpleNamespace(name="CpuArchitectureType", value="x64")],
            location_info=[], restrictions=[],
        )
        fake_compute = MagicMock()
        fake_compute.usage.list.return_value = usage_rows
        fake_compute.resource_skus.list.return_value = [sku_8c, sku_4c]
        with patch.object(app_module.function, "ComputeManagementClient", return_value=fake_compute):
            avail_6c = app_module.function.get_region_availability("sub", MagicMock(), "eastasia")
        self.assertFalse(avail_6c["skus"]["Standard_D8as_v5"]["available"])
        self.assertIn("6/6", avail_6c["skus"]["Standard_D8as_v5"]["reason"])
        self.assertTrue(avail_6c["skus"]["Standard_D4as_v5"]["available"])
        self.assertEqual(avail_6c["skus"]["Standard_D4as_v5"]["family_remaining"], 6)

        # Verify cache_only regional_prices reads Spot & non-curated PAYG prices instead of $0.05 fallback
        app_module.planner._cheap_region_cache["eastus2"] = {"prices": {"Standard_D2as_v5": 0.096}, "ts": 1e18}
        app_module.planner._spot_region_cache["eastus2"] = {"prices": {"Standard_D2as_v5": 0.011}, "ts": 1e18}
        cached_reg = app_module.planner.regional_prices(
            [], [{"location": "eastus2", "sku": "Standard_D2as_v5", "use_spot": True}], cache_only=True
        )
        self.assertEqual(cached_reg.get("eastus2", {}).get("Standard_D2as_v5"), 0.096)
        self.assertEqual(cached_reg.get(("eastus2", "spot"), {}).get("Standard_D2as_v5"), 0.011)

        # Spot VM 64G P6 disk is $0 when free P6 slots remain, and bills + advises accurately once 2 P6 slots are full
        plan = dict(app_module.planner.DEFAULT_PLAN_SETTINGS)
        spot_sim = [{"sku": "Standard_D2as_v5", "location": "eastus2", "count": 1, "disk_gb": 64, "disk_type": "Premium_LRS", "with_public_ip": False, "use_spot": True}]
        spot_alone = app_module.planner.analyze_subscription_cost([], {"disks": [], "ips": []}, plan, simulated_items=spot_sim, regional=cached_reg)
        self.assertEqual(spot_alone["disk_monthly"], 0.0)
        self.assertAlmostEqual(spot_alone["compute_monthly"], 0.011 * 730.0, places=2)

        two_free_inv = {
            "disks": [
                {"name": "d1", "size": 64, "disk_type": "Premium_LRS", "attached": True},
                {"name": "d2", "size": 64, "disk_type": "Premium_LRS", "attached": True},
            ],
            "ips": [],
        }
        spot_third = app_module.planner.analyze_subscription_cost([], two_free_inv, plan, simulated_items=spot_sim, regional=cached_reg)
        self.assertAlmostEqual(spot_third["disk_monthly"], 5.28, places=2)
        self.assertTrue(any("已用满" in w for w in spot_third["warnings"]))
        self.assertFalse(any("建议改用 P6 64G" in w for w in spot_third["warnings"]))

        # Verify 64G-capable smalldisk Windows & additional Linux images validate cleanly
        for img_key in ("WinData_2019_Small", "WinData_2016_Small", "Rocky_9_X64", "openSUSE_15_6_X64"):
            _, errs_ok = app_module.vm_form_data({
                "tag": "node01", "location": "eastasia", "size": "Standard_B2ats_v2",
                "count": "1", "os": img_key, "disk": "64", "nsg_mode": "common",
            })
            self.assertEqual(errs_ok, [], f"{img_key} failed validation: {errs_ok}")

    def test_scalpel_budget_12_month_dual_free_and_over_credit_spot_and_linkage(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        plan_12m = {
            **app_module.planner.DEFAULT_PLAN_SETTINGS,
            "credit_balance": 100.0,
            "safety_reserve": 5.0,
            "balance_updated_at": now,
            "reset_date": "2027-01-01",
        }
        dual_free_vms = [
            {"name": "x64-free", "location": "eastus2", "size": "Standard_B1s", "power_state": "运行中", "public_ips": ["198.51.100.16"]},
            {"name": "arm-free", "location": "eastus2", "size": "Standard_B2pts_v2", "power_state": "运行中", "public_ips": ["198.51.100.17"]},
        ]
        dual_inv = {
            "disks": [
                {"name": "d1", "size": 64, "disk_type": "Premium_LRS", "attached": True},
                {"name": "d2", "size": 64, "disk_type": "Premium_LRS", "attached": True},
            ],
            "ips": [{"name": "ip1", "attached": True}, {"name": "ip2", "attached": True}],
        }
        res_12m = app_module.planner.analyze_subscription_cost(dual_free_vms, dual_inv, plan_12m, now=now)
        self.assertEqual(res_12m["compute_monthly"], 0.0)
        self.assertEqual(res_12m["disk_monthly"], 0.0)
        self.assertAlmostEqual(res_12m["ip_monthly"], 7.30, places=2)
        self.assertAlmostEqual(res_12m["projected_at_reset"], 12.40, places=2)
        self.assertEqual(res_12m["verdict"], "unconfigured")
        self.assertFalse(res_12m["free_until_verified"])
        self.assertTrue(any("未核实" in w for w in res_12m["warnings"]))

        # $70 balance + $110/mo Spot triggers danger verdict & region-check budget payload
        plan_70 = {**plan_12m, "credit_balance": 70.0}
        spot_big = [{"sku": "Standard_D16as_v5", "location": "eastus2", "count": 1, "disk_gb": 64, "disk_type": "Premium_LRS", "with_public_ip": False, "use_spot": True}]
        res_over = app_module.planner.analyze_subscription_cost(
            [], {"disks": [], "ips": []}, plan_70, simulated_items=spot_big,
            regional={("eastus2", "spot"): {"Standard_D16as_v5": 110.0 / 730.0}}, now=now,
        )
        self.assertEqual(res_over["verdict"], "danger")
        self.assertGreater(res_over["monthly_burn"], res_over["estimated_remaining"])

        # Cross-page linkage: /costs/data unavailable renders linked planner block & /planner/data exposes cached cost_actual
        self.login()
        cred = app_module.Credential(
            account="LinkSub", client_id="77777777-7777-7777-7777-777777777777",
            tenant_id="88888888-8888-8888-8888-888888888888", subscription_id="99999999-9999-9999-9999-999999999999",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        cred_plan = app_module.get_or_create_plan(cred.id)
        cred_plan.credit_balance = 70.0
        cred_plan.reset_date = "2027-01-01"
        app_module.db.session.commit()

        with patch.object(app_module, "get_cached_cost_overview", side_effect=app_module.cost_management.CostManagementUnsupportedError("no api", status_code=400, error_code="BadRequest")):
            cost_res = self.client.get(f"/account/{cred.id}/costs/data")
        self.assertEqual(cost_res.status_code, 200)
        self.assertIn("成本规划联动估算", cost_res.json["html"])
        self.assertIn("70.00", cost_res.json["html"])

        app_module.cost_cache[cred.id] = {
            "signature": app_module.cost_cache_signature(cred),
            "created_at": 1e18,
            "overview": {"month_to_date": 12.34, "latest_daily_cost": 0.45, "data_through": "2026-12-13", "currency": "USD"},
        }
        with patch.object(app_module, "get_cached_vm_list", return_value=[]), \
             patch.object(app_module, "get_cached_inventory", return_value={"disks": [], "ips": [], "ai": [], "errors": []}):
            plan_res = self.client.get(f"/planner/data?credential_id={cred.id}")
        self.assertEqual(plan_res.status_code, 200)
        self.assertEqual(plan_res.json["accounts"][0]["cost_actual"]["month_to_date"], 12.34)

    def test_bank_receipt_json_and_create_status_polling(self):
        token = self.login()
        cred = app_module.Credential(
            account="ReceiptSub", client_id="12121212-1212-1212-1212-121212121212",
            tenant_id="34343434-3434-3434-3434-343434343434", subscription_id="56565656-5656-5656-5656-565656565656",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        with patch.object(app_module, "queue_operation", return_value=77) as q_op:
            res = self.client.post(
                f"/account/{cred.id}/vm/create",
                headers={"Accept": "application/json", "X-Requested-With": "fetch"},
                data={
                    "csrf_token": token,
                    "admin_password": "password",
                    "expected_subscription": cred.subscription_id,
                    "tag": "receipt-vm",
                    "location": "japaneast",
                    "size": "Standard_B2ats_v2",
                    "count": "1",
                    "os": "Debian_13_X64",
                    "disk": "64",
                    "disk_type": "Premium_LRS",
                    "with_public_ip_present": "1",
                    "with_public_ip": "1",
                },
            )
        self.assertEqual(res.status_code, 202)
        payload = res.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["receipts"]), 1)
        rc = payload["receipts"][0]
        self.assertEqual(rc["log_id"], 77)
        self.assertEqual(rc["name"], "receipt-vm")
        self.assertTrue(rc["username"].startswith("vmuser"))
        self.assertTrue(rc["password"].startswith("Aa1!"))
        q_op.assert_called_once()

        # Verify create_vm_operation includes allocated public IPs and status polling parses them
        op_log = app_module.OperationLog(
            credential_id=cred.id,
            account=cred.account,
            action="创建 VM",
            target="receipt-vm",
            status="成功",
            detail="VM 登录凭据：用户名 vmuser12345678，密码 Aa1!secretpass（公网 IPv4：198.51.100.18）（公网 IPv6：2603::1）",
        )
        app_module.db.session.add(op_log)
        app_module.db.session.commit()
        status_res = self.client.get(f"/account/{cred.id}/vm/create/{op_log.id}/status")
        self.assertEqual(status_res.status_code, 200)
        sdata = status_res.get_json()
        self.assertTrue(sdata["finished"])
        self.assertEqual(sdata["ipv4"], "198.51.100.18")
        self.assertEqual(sdata["ipv6"], "2603::1")

    def test_dual_stack_ipv6_upgrade_and_drop_ipv4(self):
        # 1. SDK function upgrades VNet + Subnet + NIC to dual-stack IPv6
        sub_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/virtualNetworks/vnet1/subnets/sub1"
        v4_pip_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/publicIPAddresses/ip-vm1"
        nic_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/networkInterfaces/nic1"
        ipv4_cfg = SimpleNamespace(
            name="ipconfig1",
            primary=True,
            private_ip_address_version="IPv4",
            subnet=SimpleNamespace(id=sub_id),
            public_ip_address=SimpleNamespace(id=v4_pip_id),
        )
        nic_obj = SimpleNamespace(location="japaneast", ip_configurations=[ipv4_cfg])
        vnet_obj = SimpleNamespace(
            location="japaneast",
            address_space=SimpleNamespace(address_prefixes=["10.0.0.0/16"]),
            subnets=[],
        )
        sub_obj = SimpleNamespace(id=sub_id, address_prefix="10.0.0.0/24", address_prefixes=["10.0.0.0/24"])
        v4_pip = SimpleNamespace(id=v4_pip_id, ip_address="198.51.100.14", sku=SimpleNamespace(name="Standard"))
        v6_pip = SimpleNamespace(
            id="/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/publicIPAddresses/ipv6-vm1",
            ip_address="2001:db8:1::1",
        )

        compute_cli = MagicMock()
        compute_cli.virtual_machines.get.return_value = SimpleNamespace(
            network_profile=SimpleNamespace(network_interfaces=[SimpleNamespace(id=nic_id, primary=True)])
        )
        net_cli = MagicMock()
        net_cli.network_interfaces.get.return_value = nic_obj
        net_cli.public_ip_addresses.get.return_value = v4_pip
        net_cli.virtual_networks.get.return_value = vnet_obj
        net_cli.virtual_networks.begin_create_or_update.return_value.result.return_value = vnet_obj
        net_cli.subnets.get.return_value = sub_obj
        net_cli.subnets.begin_create_or_update.return_value.result.return_value = sub_obj
        net_cli.public_ip_addresses.begin_create_or_update.return_value.result.return_value = v6_pip
        net_cli.network_interfaces.begin_create_or_update.return_value.result.return_value = nic_obj

        with patch.object(function, "ComputeManagementClient", return_value=compute_cli), \
             patch.object(function, "NetworkManagementClient", return_value=net_cli):
            msg = function.manage_vm_dual_stack_ipv6("s", object(), "rg1", "vm1", mode="enable_ipv6")

        self.assertIn("2001:db8:1::1", msg)
        self.assertIn("fd00:10:0::/48", vnet_obj.address_space.address_prefixes)
        self.assertIn("fd00:10:0:1::/64", sub_obj.address_prefixes)
        self.assertEqual(len(nic_obj.ip_configurations), 2)
        self.assertEqual(nic_obj.ip_configurations[1]["private_ip_address_version"], "IPv6")
        self.assertFalse(nic_obj.ip_configurations[1]["primary"])

        # 2. Drop paid IPv4 safely detaches public_ip_address & deletes IPv4 resource
        nic_after_drop = SimpleNamespace(
            location="japaneast",
            ip_configurations=[SimpleNamespace(
                name="ipconfig1", primary=True, private_ip_address_version="IPv4", public_ip_address=None
            )],
        )
        net_cli.network_interfaces.get.side_effect = [nic_obj, nic_after_drop]
        with patch.object(function, "ComputeManagementClient", return_value=compute_cli), \
             patch.object(function, "NetworkManagementClient", return_value=net_cli):
            drop_msg = function.manage_vm_dual_stack_ipv6("s", object(), "rg1", "vm1", mode="drop_ipv4")
        self.assertIn("198.51.100.14", drop_msg)
        self.assertIsNone(ipv4_cfg.public_ip_address)
        net_cli.public_ip_addresses.begin_delete.assert_called_once_with("rg1", "ip-vm1")

        # 3. Route & template render check
        token = self.login()
        cred = app_module.Credential(
            account="DualSub", client_id="99119911-1111-1111-1111-111111111111",
            tenant_id="99229922-2222-2222-2222-222222222222", subscription_id="sub-dual",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        with patch.object(app_module, "queue_operation", return_value=88) as q_op:
            res = self.client.post(
                f"/account/{cred.id}/vm/ipv6",
                data={
                    "csrf_token": token,
                    "expected_subscription": "sub-dual",
                    "resource_group": "rg1",
                    "vm_name": "vm1",
                    "ipv6_mode": "enable_ipv6",
                },
            )
        self.assertEqual(res.status_code, 302)
        q_op.assert_called_once()
        self.assertEqual(q_op.call_args.args[1], "配置双栈 IPv6")
        with app_module.app.test_request_context():
            rendered = app_module.render_template(
                "_vm_rows.html",
                vms=[SimpleNamespace(name="vm1", resource_group="rg1", location="eastus2", size="Standard_B2ats_v2", power_state="运行中", public_ips=["198.51.100.14", "2603::1"], details_error=None)],
                credential=cred,
            )
        self.assertIn("双栈 IPv6", rendered)
        self.assertIn('data-has-v4="1"', rendered)
        self.assertIn('data-has-v6="1"', rendered)

    def test_discover_education_grant_falls_back_to_mca_billing_lots(self):
        fake_cred = MagicMock()
        fake_cred.get_token.return_value = SimpleNamespace(token="tok")
        empty_grants = MagicMock(status_code=200)
        empty_grants.json.return_value = {"value": []}
        ba_resp = MagicMock(status_code=200)
        ba_resp.json.return_value = {
            "value": [{
                "name": "ba-1",
                "properties": {"billingProfiles": {"value": [{"name": "bp-1"}]}},
            }]
        }
        lots_resp = MagicMock(status_code=200)
        lots_resp.json.return_value = {
            "value": [{
                "properties": {
                    "remainingBalance": {"value": 84.52, "currency": "USD"},
                    "originalAmount": {"value": 100.0, "currency": "USD"},
                    "expirationDate": "2027-09-30T00:00:00Z",
                }
            }]
        }
        with patch.object(azure_auth.requests, "get", side_effect=[empty_grants, ba_resp, lots_resp]):
            res = azure_auth.discover_education_grant(fake_cred, "sub-1")
        self.assertTrue(res["ok"])
        self.assertEqual(res["remaining_amount"], 84.52)
        self.assertEqual(res["expiration_date"], "2027-09-30")
        self.assertEqual(res["source"], "billing_lots")

    def test_renewed_active_grant_and_unscoped_billing_profile_grant(self):
        # 1. Renewed account returns 1 Inactive + 1 Active grant for the same subscription
        fake_cred = MagicMock()
        fake_cred.get_token.return_value = SimpleNamespace(token="tok")
        grants = [
            {
                "id": "/providers/Microsoft.Billing/billingAccounts/ba/billingProfiles/bp/providers/Microsoft.Education/grants/old",
                "properties": {"subscriptionId": "sub-r", "status": "Inactive", "remainingBudget": {"value": 0, "currency": "USD"}},
            },
            {
                "id": "/providers/Microsoft.Billing/billingAccounts/ba/billingProfiles/bp/providers/Microsoft.Education/grants/new",
                "properties": {"subscriptionId": "sub-r", "status": "Active", "remainingBudget": {"value": 96.4, "currency": "USD"}, "expirationDate": "2027-10-01T00:00:00Z"},
            },
        ]
        g_resp = MagicMock(status_code=200)
        g_resp.json.return_value = {"value": grants}
        no_sum = MagicMock(status_code=404)
        with patch.object(azure_auth.requests, "get", side_effect=[g_resp, no_sum, no_sum]):
            res = azure_auth.discover_education_grant(fake_cred, "sub-r")
        self.assertTrue(res["ok"])
        self.assertEqual(res["remaining_amount"], 96.4)
        self.assertEqual(res["expiration_date"], "2027-10-01")

        # 2. Single billing-profile grant without properties.subscriptionId matches unscoped
        unscoped = [{
            "id": "/providers/Microsoft.Billing/billingAccounts/ba2/billingProfiles/bp2/providers/Microsoft.Education/grants/g1",
            "properties": {"status": "Active", "remainingBudget": {"value": 77.2, "currency": "USD"}},
        }]
        u_resp = MagicMock(status_code=200)
        u_resp.json.return_value = {"value": unscoped}
        with patch.object(azure_auth.requests, "get", side_effect=[u_resp, no_sum, no_sum]):
            res2 = azure_auth.discover_education_grant(fake_cred, "sub-unscoped")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["remaining_amount"], 77.2)
        self.assertEqual(res2["subscription_id"], "sub-unscoped")

    def test_planner_ip_and_disk_breakdowns_and_multi_grant_candidates(self):
        inv = {
            "ips": [
                {"name": "ip-v4", "resource_group": "rg1", "location": "eastus2", "address": "198.51.100.19", "version": "IPv4", "sku": "Standard", "attached": True},
                {"name": "ip-orphan", "resource_group": "rg-old", "location": "eastus2", "address": "198.51.100.20", "version": "IPv4", "sku": "Standard", "attached": False},
                {"name": "ip-v6", "resource_group": "rg1", "location": "eastus2", "address": "2603::1", "version": "IPv6", "sku": "Standard", "attached": True},
            ],
            "disks": [
                {"name": "disk-p6-1", "resource_group": "rg1", "location": "eastus2", "size": 64, "sku": "Premium_LRS", "attached": True},
                {"name": "disk-p6-2", "resource_group": "rg2", "location": "eastus2", "size": 64, "sku": "Premium_LRS", "attached": True},
                {"name": "disk-orphan", "resource_group": "rg3", "location": "eastus2", "size": 64, "sku": "Premium_LRS", "attached": False},
            ],
            "errors": [],
        }
        vms = [{
            "name": "vm1", "resource_group": "rg1", "location": "eastus2", "size": "Standard_B2ats_v2",
            "power_state": "运行中", "public_ips": ["198.51.100.19", "2603::1"],
        }]
        res = planner.analyze_subscription_cost(vms, inv, planner.DEFAULT_PLAN_SETTINGS)
        self.assertEqual(len(res["ip_breakdown"]), 3)
        by_ip = {i["name"]: i for i in res["ip_breakdown"]}
        self.assertEqual(by_ip["ip-v4"]["monthly_cost"], 3.65)
        self.assertIn("孤儿", by_ip["ip-orphan"]["billing_note"])
        self.assertEqual(by_ip["ip-v6"]["monthly_cost"], 0.0)
        self.assertEqual(len(res["disk_breakdown"]), 3)
        by_disk = {d["name"]: d for d in res["disk_breakdown"]}
        self.assertTrue(by_disk["disk-p6-1"]["free_covered"])
        self.assertFalse(by_disk["disk-orphan"]["free_covered"])
        self.assertGreater(by_disk["disk-orphan"]["monthly_cost"], 0.0)

        # Multi-grant candidate fallback when 2 active grants match without single uniqueness
        fake_cred = MagicMock()
        fake_cred.get_token.return_value = SimpleNamespace(token="tok")
        two_active = [
            {"name": "g-a", "properties": {"subscriptionId": "sub-m", "status": "Active", "remainingBudget": {"value": 64.5, "currency": "USD"}, "expirationDate": "2027-05-01T00:00:00Z"}},
            {"name": "g-b", "properties": {"subscriptionId": "sub-m", "status": "Active", "remainingBudget": {"value": 12.0, "currency": "USD"}, "expirationDate": "2026-12-31T00:00:00Z"}},
        ]
        m_resp = MagicMock(status_code=200)
        m_resp.json.return_value = {"value": two_active}
        with patch.object(azure_auth.requests, "get", return_value=m_resp):
            g_res = azure_auth.discover_education_grant(fake_cred, "sub-m")
        self.assertFalse(g_res["ok"])
        self.assertEqual(len(g_res["candidates"]), 2)
        self.assertEqual(g_res["candidates"][0]["remaining_amount"], 64.5)

    def test_deploy_panel_shows_existing_vms_and_rejects_incomplete_vm_cache(self):
        self.login()
        cred = app_module.Credential(
            account="DeployVmSub", client_id="11111111-1111-1111-1111-111111111111",
            tenant_id="22222222-2222-2222-2222-222222222222", subscription_id="44444444-4444-4444-4444-444444444444",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        # Legacy/incomplete vms cache with size="-" must be rejected and ignored
        sig = app_module.vm_cache_signature(cred)
        app_module._l2_cache_set(f"vms:{cred.id}", [{"name": "DemoNode", "location": "belgiumcentral", "size": "-"}], sig)
        app_module._l2_cache_set(f"vms_v2:{cred.id}", [{"name": "DemoNode", "location": "belgiumcentral", "size": "-"}], sig)
        self.assertIsNone(app_module.cached_vm_list(cred, 10.0, 86400))

        valid_vms = [{
            "name": "DemoNode", "resource_group": "DEMONODE1", "location": "belgiumcentral",
            "size": "Standard_B2ats_v2", "power_state": "运行中",
            "public_ips": ["198.51.100.13"], "os_disk": {"name": "d1", "size": 64, "sku": "Premium_LRS"},
        }]
        valid_inv = {
            "disks": [{"name": "d1", "resource_group": "DEMONODE1", "location": "belgiumcentral", "size": 64, "sku": "Premium_LRS", "attached": True}],
            "ips": [{"name": "ip1", "resource_group": "DEMONODE1", "location": "belgiumcentral", "address": "198.51.100.13", "version": "IPv4", "sku": "Standard", "attached": True}],
            "ai": [], "errors": [],
        }
        app_module._l2_cache_set(f"vms_v2:{cred.id}", valid_vms, sig)
        app_module._l2_cache_set(f"inv:{cred.id}", valid_inv, sig)

        res = self.client.get(f"/account/{cred.id}/vm/create")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("本订阅已开实例（<span id=\"existing-vms-count\">1</span> 台）", html)
        self.assertIn("DemoNode", html)
        self.assertIn("P6 免费盘 1/2", html)
        # Standard_B2ats_v2 is already occupied, so default free SKU shifts to Standard_B2pts_v2
        self.assertIn('id="vm-size-value" value="Standard_B2pts_v2"', html)

        with patch.object(app_module, "get_cached_region_availability", return_value={
            "location": "belgiumcentral", "quotas": [], "skus": {"Standard_B2ats_v2": {"name": "Standard_B2ats_v2", "available": True, "vcpus": 2, "memory_gb": 1, "arch": "x64", "reason": "可开"}}
        }), patch.object(planner, "fetch_cheap_region_prices", return_value={"Standard_B2ats_v2": 0.01}), \
                patch.object(planner, "fetch_retail_vm_prices", return_value={}), \
                patch.object(planner, "fetch_spot_region_prices", return_value={}):
            reg = self.client.get(f"/account/{cred.id}/region-check?location=belgiumcentral").get_json()
        self.assertTrue(reg["budget"]["inventory_complete"])
        self.assertEqual(reg["budget"]["free_disks_used"], 1)
        self.assertEqual(len(reg["budget"]["existing_vms"]), 1)
        self.assertEqual(reg["budget"]["existing_vms"][0]["sku"], "Standard_B2ats_v2")

    def test_free_tier_evidence_from_grant_history_and_billing_snapshot(self):
        fake_cred = MagicMock()
        fake_cred.get_token.return_value = SimpleNamespace(token="tok")

        # 1. Single active grant records first_grant + effectiveDate
        single_resp = MagicMock(status_code=200)
        single_resp.json.return_value = {"value": [{
            "name": "g-first",
            "properties": {
                "subscriptionId": "sub-ev",
                "status": "Active",
                "effectiveDate": "2026-10-07T00:00:00Z",
                "expirationDate": "2027-10-07T00:00:00Z",
                "remainingBudget": {"value": 90.87, "currency": "USD"},
            },
        }]}
        with patch.object(azure_auth.requests, "get", return_value=single_resp):
            g_first = azure_auth.discover_education_grant(fake_cred, "sub-ev")
        self.assertTrue(g_first["ok"])
        self.assertEqual(g_first["effective_date"], "2026-10-07")
        self.assertEqual(g_first["grant_count"], 1)
        self.assertFalse(g_first["has_inactive_history"])

        # 2. Inactive prior grant flags has_inactive_history=True
        renew_resp = MagicMock(status_code=200)
        renew_resp.json.return_value = {"value": [
            {"name": "g-old", "properties": {"subscriptionId": "sub-ev", "status": "Inactive", "effectiveDate": "2025-10-07T00:00:00Z", "expirationDate": "2026-10-07T00:00:00Z", "remainingBudget": {"value": 0.0, "currency": "USD"}}},
            {"name": "g-new", "properties": {"subscriptionId": "sub-ev", "status": "Active", "effectiveDate": "2026-10-07T00:00:00Z", "expirationDate": "2027-10-07T00:00:00Z", "remainingBudget": {"value": 100.0, "currency": "USD"}}},
        ]}
        with patch.object(azure_auth.requests, "get", return_value=renew_resp):
            g_renew = azure_auth.discover_education_grant(fake_cred, "sub-ev")
        self.assertTrue(g_renew["ok"])
        self.assertEqual(g_renew["grant_count"], 2)
        self.assertTrue(g_renew["has_inactive_history"])

        # 3. Planner combines billing zero-compute+disk evidence without faking cycle_available
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        plan = {
            **planner.DEFAULT_PLAN_SETTINGS,
            "credit_balance": 90.87,
            "balance_confirmed": True,
            "balance_updated_at": now,
            "reset_date": "2027-10-07",
            "credit_effective_date": "2026-10-07",
            "grant_history_note": "first_grant",
            "free_until": "",
        }
        vms = [{"name": "DemoNode", "location": "belgiumcentral", "size": "Standard_B2ats_v2", "power_state": "运行中", "public_ips": ["198.51.100.13"]}]
        inv = {"disks": [{"name": "d1", "size": 64, "sku": "Premium_LRS", "attached": True}], "ips": [{"name": "ip1", "address": "198.51.100.13", "version": "IPv4", "attached": True}], "errors": []}
        bill_zero = {"data_through": "2026-12-15", "evidence": {"status": "free_verified_in_bill", "summary": "VM 计算 0 · 托管盘 0 · 公网 IP 1.725"}}
        res_backed = planner.analyze_subscription_cost(vms, inv, plan, now=now, bill_snapshot=bill_zero)
        self.assertEqual(res_backed["free_evidence"]["state"], "bill_backed")
        self.assertTrue(res_backed["free_evidence"]["bill_confirmed_zero"])
        self.assertTrue(res_backed["free_evidence"]["can_suggest_reset_date"])
        self.assertIsNone(res_backed["cycle_available"])
        self.assertTrue(any("计算与磁盘均为 $0" in w for w in res_backed["warnings"]))

        # Renewed grant suppresses auto-suggest reset date
        res_renew = planner.analyze_subscription_cost(vms, inv, {**plan, "grant_history_note": "renewed_grant"}, now=now, bill_snapshot=bill_zero)
        self.assertFalse(res_renew["free_evidence"]["can_suggest_reset_date"])

        # Paid compute/disk detected flags bill_paid warning
        bill_paid = {"data_through": "2026-12-16", "evidence": {"status": "paid_detected", "summary": "VM 计算 0.25 · 托管盘 0 · 公网 IP 1.725"}}
        res_paid = planner.analyze_subscription_cost(vms, inv, plan, now=now, bill_snapshot=bill_paid)
        self.assertEqual(res_paid["free_evidence"]["state"], "bill_paid")
        self.assertTrue(res_paid["free_evidence"]["bill_paid_detected"])
        self.assertFalse(res_paid["free_evidence"]["can_suggest_reset_date"])
        self.assertTrue(any("实际账单已出现计算或磁盘扣费" in w for w in res_paid["warnings"]))

    def test_basic_dynamic_ipv4_upgrade_and_planner_classification(self):
        from azure import function

        # 1. Upgrading Basic Dynamic IPv4 requires NSG on NIC or subnet to prevent lockout
        nic_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/networkInterfaces/nic1"
        sub_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/virtualNetworks/vnet1/subnets/default"
        old_pip_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/publicIPAddresses/debian12-ip"
        new_pip_id = "/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/publicIPAddresses/debian12-ip-std"

        ipv4_cfg = SimpleNamespace(
            name="ipconfig1", primary=True, private_ip_address_version="IPv4",
            subnet=SimpleNamespace(id=sub_id), public_ip_address=SimpleNamespace(id=old_pip_id),
        )
        nic_no_nsg = SimpleNamespace(location="japaneast", ip_configurations=[ipv4_cfg], network_security_group=None)
        sub_no_nsg = SimpleNamespace(id=sub_id, network_security_group=None)
        old_pip = SimpleNamespace(id=old_pip_id, location="japaneast", ip_address="198.51.100.11", sku=SimpleNamespace(name="Basic"))

        compute_cli = MagicMock()
        compute_cli.virtual_machines.get.return_value = SimpleNamespace(
            network_profile=SimpleNamespace(network_interfaces=[SimpleNamespace(id=nic_id, primary=True)])
        )
        net_cli = MagicMock()
        net_cli.network_interfaces.get.return_value = nic_no_nsg
        net_cli.public_ip_addresses.get.return_value = old_pip
        net_cli.subnets.get.return_value = sub_no_nsg

        with patch.object(function, "ComputeManagementClient", return_value=compute_cli), \
             patch.object(function, "NetworkManagementClient", return_value=net_cli):
            with self.assertRaises(RuntimeError) as ctx:
                function.manage_vm_dual_stack_ipv6("s", object(), "rg1", "vm1", mode="upgrade_v4_standard")
        self.assertIn("安全组", str(ctx.exception))

        # 2. When NSG is present, upgrade swaps Basic IPv4 -> Standard Static IPv4 and deletes Basic IP
        nic_with_nsg = SimpleNamespace(
            location="japaneast",
            ip_configurations=[ipv4_cfg],
            network_security_group=SimpleNamespace(id="/subscriptions/s/resourceGroups/rg1/providers/Microsoft.Network/networkSecurityGroups/nsg1"),
        )
        nic_after_upgrade = SimpleNamespace(
            location="japaneast",
            ip_configurations=[SimpleNamespace(public_ip_address=SimpleNamespace(id=new_pip_id))],
        )
        new_pip = SimpleNamespace(id=new_pip_id, ip_address="198.51.100.21")
        net_cli.network_interfaces.get.side_effect = [nic_with_nsg, nic_after_upgrade]
        net_cli.public_ip_addresses.begin_create_or_update.return_value.result.return_value = new_pip

        with patch.object(function, "ComputeManagementClient", return_value=compute_cli), \
             patch.object(function, "NetworkManagementClient", return_value=net_cli):
            msg = function.manage_vm_dual_stack_ipv6("s", object(), "rg1", "vm1", mode="upgrade_v4_standard")
        self.assertIn("198.51.100.11", msg)
        self.assertIn("198.51.100.21", msg)
        net_cli.public_ip_addresses.begin_delete.assert_called_once_with("rg1", "debian12-ip")

        # 3. Route accepts upgrade_v4_standard
        token = self.login()
        cred = app_module.Credential(
            account="BasicSub", client_id="77119911-1111-1111-1111-111111111111",
            tenant_id="77229922-2222-2222-2222-222222222222", subscription_id="sub-basic",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        with patch.object(app_module, "queue_operation", return_value=99) as q_op:
            res = self.client.post(
                f"/account/{cred.id}/vm/ipv6",
                data={
                    "csrf_token": token,
                    "expected_subscription": "sub-basic",
                    "resource_group": "rg1",
                    "vm_name": "vm1",
                    "ipv6_mode": "upgrade_v4_standard",
                },
            )
        self.assertEqual(res.status_code, 302)
        q_op.assert_called_once()
        self.assertEqual(q_op.call_args[0][1], "升级 Standard IPv4")

        # 4. Planner treats attached Basic IPv4 as $0 by default (matching live bill),
        # propagates free IPv4 to VM rows, and switches back to billed if real bill shows >0
        inv = {
            "disks": [],
            "ips": [
                {"name": "debian12-ip", "location": "japaneast", "address": "198.51.100.11", "version": "IPv4", "sku": "Basic", "allocation": "Dynamic", "attached": True},
                {"name": "stopped-dyn", "location": "japaneast", "address": "待分配", "version": "IPv4", "sku": "Basic", "allocation": "Dynamic", "attached": True},
                {"name": "uk-ip", "location": "uksouth", "address": "198.51.100.22", "version": "IPv4", "sku": "Standard", "allocation": "Static", "attached": True},
            ],
            "errors": [],
        }
        vms_basic = [
            {"name": "debian12", "location": "japaneast", "size": "Standard_B1s", "power_state": "运行中", "public_ips": ["198.51.100.11"]},
            {"name": "uk", "location": "uksouth", "size": "Standard_B2ats_v2", "power_state": "运行中", "public_ips": ["198.51.100.22"]},
        ]
        bill_example = {
            "data_through": "2026-12-17",
            "is_empty": False,
            "resources": [
                {"name": "debian12-ip", "resource_type": "microsoft.network/publicipaddresses", "cost": 0.0},
                {"name": "uk-ip", "resource_type": "microsoft.network/publicipaddresses", "cost": 1.48},
            ],
        }
        res_plan = planner.analyze_subscription_cost(vms_basic, inv, planner.DEFAULT_PLAN_SETTINGS, bill_snapshot=bill_example)
        by_name = {i["name"]: i for i in res_plan["ip_breakdown"]}
        by_vm = {v["name"]: v for v in res_plan["vm_breakdown"]}
        self.assertEqual(by_name["debian12-ip"]["monthly_cost"], 0.0)
        self.assertIn("账单实测 $0", by_name["debian12-ip"]["billing_note"])
        self.assertEqual(by_name["debian12-ip"]["allocation"], "Dynamic")
        self.assertEqual(by_vm["debian12"]["ip_monthly_cost"], 0.0)
        self.assertEqual(by_name["stopped-dyn"]["monthly_cost"], 0.0)
        self.assertIn("已停机释放", by_name["stopped-dyn"]["billing_note"])
        self.assertEqual(by_name["uk-ip"]["monthly_cost"], 3.65)
        self.assertEqual(by_vm["uk"]["ip_monthly_cost"], 3.65)
        self.assertEqual(res_plan["ip_monthly"], 3.65)

        # If bill shows positive charge on Basic IP, charge it instead
        bill_charged = {
            "data_through": "2026-12-17",
            "is_empty": False,
            "resources": [{"name": "debian12-ip", "resource_type": "microsoft.network/publicipaddresses", "cost": 1.25}],
        }
        res_charged = planner.analyze_subscription_cost(vms_basic, inv, planner.DEFAULT_PLAN_SETTINGS, bill_snapshot=bill_charged)
        by_name_charged = {i["name"]: i for i in res_charged["ip_breakdown"]}
        self.assertEqual(by_name_charged["debian12-ip"]["monthly_cost"], 3.65)
        self.assertIn("实测已计费", by_name_charged["debian12-ip"]["billing_note"])

        # 5. Fleet page exposes per-subscription balance pills in top KPI & header
        fleet_resp = self.client.get("/fleet")
        self.assertEqual(fleet_resp.status_code, 200)
        self.assertIn("kpi-balance-pill", fleet_resp.get_data(as_text=True))
        self.assertIn("fleet-balance-pill", fleet_resp.get_data(as_text=True))
        self.assertIn("fleet-evidence-card", fleet_resp.get_data(as_text=True))

    def test_mfa_device_login_claims_amr_detection_and_error_translation(self):
        # 1. _extract_mfa_state inspects AMR claims accurately
        self.assertEqual(azure_auth._extract_mfa_state({"id_token_claims": {"amr": ["pwd"]}}), (["pwd"], False))
        self.assertEqual(azure_auth._extract_mfa_state({"id_token_claims": {"amr": ["pwd", "mfa"]}}), (["pwd", "mfa"], True))
        self.assertEqual(azure_auth._extract_mfa_state({}), ([], None))

        # 2. start_device_login passes claims_challenge only when require_mfa=True
        fake_pca = MagicMock()
        fake_pca.initiate_device_flow.return_value = {"user_code": "ABCD-1234", "verification_uri": "https://microsoft.com/devicelogin", "expires_in": 900}
        with patch.object(azure_auth.msal, "PublicClientApplication", return_value=fake_pca), \
             patch.object(azure_auth.threading, "Thread"):
            azure_auth.start_device_login(tenant_id="common", require_mfa=False)
            fake_pca.initiate_device_flow.assert_called_with(scopes=list(azure_auth.DEFAULT_MANAGEMENT_SCOPES))
            azure_auth.start_device_login(tenant_id="common", require_mfa=True)
            fake_pca.initiate_device_flow.assert_called_with(
                scopes=list(azure_auth.DEFAULT_MANAGEMENT_SCOPES),
                claims_challenge=azure_auth.MFA_CLAIMS_CHALLENGE,
            )

        # 3. Task and route error translators explain RequestDisallowedByAzure MFA block
        raw_err = RuntimeError(
            "(RequestDisallowedByAzure) Resource 'vnet-belgiumcentral-1' was disallowed by Azure: "
            "You are receiving this error because you tried to create, update or delete Azure resources "
            "without authenticating through MFA. To resolve this error, go to https://aka.ms/MFAforAzure."
        )
        detail = app_module.task_error_detail(raw_err)
        self.assertIn("RequestDisallowedByAzure", detail)
        self.assertIn("Authenticator", detail)
        self.assertIn("服务主体", detail)
        self.assertIn("vnet-belgiumcentral-1", detail)
        self.assertIn("MFA", app_module.friendly_error_message(raw_err))

        # 4. /account/azure-login/start forwards require_mfa flag
        token = self.login()
        with patch.object(app_module.azure_auth, "start_device_login", return_value={"flow_id": "f1", "user_code": "X1"}) as start_mock:
            res = self.client.post(
                "/account/azure-login/start",
                json={"tenant_id": "common", "require_mfa": True},
                headers={"X-CSRFToken": token},
            )
        self.assertEqual(res.status_code, 200)
        start_mock.assert_called_once_with(tenant_id="common", require_mfa=True)

    def test_price_bundle_stale_fallback_and_cached_region_check_preservation(self):
        self.login()
        cred = app_module.Credential(
            account="PriceFallbackSub", client_id="88119911-1111-1111-1111-111111111111",
            tenant_id="88229922-2222-2222-2222-222222222222", subscription_id="sub-pf",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        # Save an expired (> 6h, < 30d) price bundle for belgiumcentral
        stale_bundle = {
            "cheap": {"Standard_B2ts_v2": 0.012, "Standard_B2ats_v2": 0.0108},
            "spot": {"Standard_B2ts_v2": 0.006848},
        }
        import time as _time
        app_module._l2_cache_set("prices_bundle_v2:belgiumcentral", stale_bundle)
        row = app_module.ApiCache.query.filter_by(key="prices_bundle_v2:belgiumcentral").first()
        row.created_epoch = _time.time() - (planner.PRICE_CACHE_SECONDS + 3600)
        app_module.db.session.commit()

        planner._cheap_region_cache.clear()
        planner._spot_region_cache.clear()

        # 1. Live retail failure must fall back to stale L2 bundle instead of empty prices
        with patch.object(planner.pacing.retail, "send", side_effect=RuntimeError("network blip")):
            cheap, spot = planner._load_region_price_bundle("belgiumcentral")
        self.assertEqual(cheap["Standard_B2ts_v2"], 0.012)
        self.assertEqual(spot["Standard_B2ts_v2"], 0.006848)

        # 2. Cached region check uses stale bundle instead of dropping prices after 6h
        avail = {
            "location": "belgiumcentral",
            "quotas": [{"name": "cores", "label": "Total Regional vCPUs", "current": 2, "limit": 6, "remaining": 4}],
            "skus": {
                "Standard_D1_v2": {"name": "Standard_D1_v2", "vcpus": 1, "memory_gb": 3.5, "arch": "x64", "available": True, "reason": "可用"},
                "Standard_B2ts_v2": {"name": "Standard_B2ts_v2", "vcpus": 2, "memory_gb": 1.0, "arch": "x64", "available": True, "reason": "可用"},
                "Standard_B2ats_v2": {"name": "Standard_B2ats_v2", "vcpus": 2, "memory_gb": 1.0, "arch": "x64", "available": True, "reason": "可用"},
            },
        }
        app_module._l2_cache_set("region:{}:belgiumcentral".format(cred.id), avail, app_module.vm_cache_signature(cred))
        resp = self.client.get("/account/{}/region-check?location=belgiumcentral&cached=1".format(cred.id))
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        by_other = {s["name"]: s for s in data["other_skus"]}
        self.assertEqual(by_other["Standard_B2ts_v2"]["monthly_rate"], round(0.012 * planner.HOURS_PER_MONTH, 2))
        self.assertGreater(len(data["spot_bargains"]), 0)

        # 3. Full-region accounts (empty policy []) persist policy_locs cache so switching regions doesn't re-hit ARM Policy
        app_module.refresh_times.clear()
        with patch.object(app_module.azure_auth, "discover_allowed_locations", return_value=[]) as pol_mock:
            locs_first = app_module.sync_allowed_locations_for_record(cred)
            app_module.refresh_times.clear()
            locs_second = app_module.sync_allowed_locations_for_record(cred)
        self.assertEqual(locs_first, [])
        self.assertEqual(locs_second, [])
        pol_mock.assert_called_once()

    def test_gbp_and_usd_multi_currency_isolation(self):
        token = self.login()
        cred_gbp = app_module.Credential(
            account="UK-Student", auth_type="device_token",
            client_id="c1", tenant_id="t1", subscription_id="sub-gbp-1",
        )
        cred_usd = app_module.Credential(
            account="US-Student", auth_type="device_token",
            client_id="c2", tenant_id="t2", subscription_id="sub-usd-1",
        )
        cred_gbp.set_client_secret("sec1")
        cred_usd.set_client_secret("sec2")
        app_module.db.session.add_all([cred_gbp, cred_usd])
        app_module.db.session.commit()

        # 1. Syncing a GBP Education grant must succeed, update currency & default IP/disk rates, and preserve USD account
        gbp_grant = {
            "ok": True,
            "remaining_amount": 75.40,
            "subscription_id": "sub-gbp-1",
            "currency": "GBP",
            "expiration_date": "2027-12-01",
            "grant_count": 1,
            "has_inactive_history": False,
        }
        with patch.object(app_module, "azure_credential", return_value=MagicMock()), \
             patch.object(app_module.azure_auth, "discover_education_grant", return_value=gbp_grant), \
             patch.object(app_module, "sync_allowed_locations_for_record", return_value=["uksouth"]):
            sync_res = self.client.post(f"/account/{cred_gbp.id}/sync-credit", headers={"X-CSRFToken": token})
        self.assertEqual(sync_res.status_code, 200)
        sync_json = sync_res.get_json()
        self.assertTrue(sync_json["ok"])
        self.assertIn("£75.40", sync_json["message"])
        self.assertIn("GBP", sync_json["message"])

        plan_gbp = app_module.SubscriptionPlan.query.filter_by(credential_id=cred_gbp.id).first()
        plan_usd = app_module.get_or_create_plan(cred_usd.id)
        self.assertEqual(plan_gbp.currency, "GBP")
        self.assertAlmostEqual(plan_gbp.public_ip_hourly_rate, 0.0038, places=4)
        self.assertAlmostEqual(plan_gbp.disk_64_monthly_rate, 4.05, places=2)
        self.assertEqual(plan_usd.currency, "USD")

        # 2. Retail price bundles stay cleanly isolated between GBP and USD for the same Azure region
        app_module._l2_cache_set("prices_bundle_v2:GBP:uksouth", {
            "cheap": {"Standard_B2ats_v2": 0.0081},
            "spot": {"Standard_B2ats_v2": 0.0073},
        })
        app_module._l2_cache_set("prices_bundle_v2:uksouth", {
            "cheap": {"Standard_B2ats_v2": 0.0108},
            "spot": {"Standard_B2ats_v2": 0.0089},
        })
        planner._cheap_region_cache.clear()
        planner._spot_region_cache.clear()
        uk_prices_gbp = planner.regional_prices([{"location": "uksouth", "sku": "Standard_B2ats_v2"}], cache_only=True, currency_code="GBP")
        uk_prices_usd = planner.regional_prices([{"location": "uksouth", "sku": "Standard_B2ats_v2"}], cache_only=True, currency_code="USD")
        self.assertAlmostEqual(uk_prices_gbp["uksouth"]["Standard_B2ats_v2"], 0.0081, places=4)
        self.assertAlmostEqual(uk_prices_usd["uksouth"]["Standard_B2ats_v2"], 0.0108, places=4)

        # 3. Planner analysis & /costs/data finance bridge render £ for GBP without USD fallback leakage
        analysis = planner.analyze_subscription_cost(
            [], {"disks": [], "ips": [{"name": "uk-ip", "version": "IPv4", "sku": "Standard", "allocation": "Static", "attached": True}], "errors": []},
            app_module.plan_to_dict(plan_gbp),
        )
        self.assertEqual(analysis["currency"], "GBP")
        self.assertEqual(analysis["currency_symbol"], "£")
        self.assertAlmostEqual(analysis["ip_monthly"], round(0.0038 * 730, 2), places=2)

        # 4. Cached bill with GBP on an uncalibrated USD default plan auto-syncs plan currency on /costs/data
        cred_bill_gbp = app_module.Credential(
            account="UK-Bill-Sub", auth_type="device_token",
            client_id="c3", tenant_id="t3", subscription_id="sub-bill-gbp",
        )
        cred_bill_gbp.set_client_secret("sec3")
        app_module.db.session.add(cred_bill_gbp)
        app_module.db.session.commit()
        p_bill = app_module.get_or_create_plan(cred_bill_gbp.id)
        p_bill.credit_balance = 75.40
        p_bill.balance_confirmed = True
        app_module.db.session.commit()
        bill_overview = {
            "month_to_date": 1.48, "latest_daily_cost": 0.02, "peak_daily_cost": 0.09,
            "data_through": "2026-12-17", "peak_daily_date": "2026-12-09",
            "currency": "GBP", "daily": [], "services": [], "resources": [],
            "warnings": [], "is_empty": False,
            "fetched_at": datetime.now(timezone.utc),
        }
        with patch.object(app_module, "cached_cost_overview", return_value=bill_overview):
            cost_res = self.client.get(f"/account/{cred_bill_gbp.id}/costs/data?cached=1")
        self.assertEqual(cost_res.status_code, 200)
        html = cost_res.get_json()["html"]
        self.assertIn("1.48", html)
        self.assertIn("GBP", html)
        self.assertIn("£75.40", html)
        self.assertNotIn("$75.40", html)
        migrated_plan = app_module.SubscriptionPlan.query.filter_by(credential_id=cred_bill_gbp.id).first()
        self.assertEqual(migrated_plan.currency, "GBP")

    def test_pre_vm_rejection_auto_deletes_new_group_and_fx_conversion(self):
        token = self.login()
        cred = app_module.Credential(
            account="FX-Test", auth_type="device_token",
            client_id="cfx", tenant_id="tfx", subscription_id="sub-fx-1",
        )
        cred.set_client_secret("secfx")
        app_module.db.session.add(cred)
        app_module.db.session.commit()

        # 1. Pre-VM 4xx network/NSG rejection inside create_vm_operation cleans up the brand-new RG automatically
        err_4xx = function.HttpResponseError(message="InvalidTagName")
        err_4xx.status_code = 400
        with patch.object(function, "create_resource_group") as rg_create, \
             patch.object(function, "create_or_update_vm", side_effect=function.PreVmCreationError("bad tag")), \
             patch.object(function, "delete_vm") as rg_del:
            with self.assertRaises(RuntimeError) as ctx:
                app_module.create_vm_operation(
                    "sub-fx-1", object(), "Demo-Group", "eastus", "u", "pw",
                    "Standard_B2ats_v2", "Debian_13_X64", "", 64,
                )
            rg_create.assert_called_once()
            rg_del.assert_called_once_with("sub-fx-1", unittest.mock.ANY, "Demo-Group")
            self.assertIn("已自动清理本次新建的资源组 Demo-Group", str(ctx.exception))

        # A failed deployment does not prove ownership of an existing resource group.
        fail_log = app_module.OperationLog(
            credential_id=cred.id, account=cred.account, action="创建 VM",
            target="Demo-Group", status="失败", detail="创建未完成，已保留资源组 Demo-Group",
        )
        app_module.db.session.add(fail_log)
        app_module.db.session.commit()
        logs_res = self.client.get("/logs")
        self.assertEqual(logs_res.status_code, 200)
        self.assertNotIn("删资源组", logs_res.get_data(as_text=True))

        status_res = self.client.get(f"/account/{cred.id}/vm/create/{fail_log.id}/status")
        self.assertEqual(status_res.status_code, 200)
        st = status_res.get_json()
        self.assertNotIn("delete_rg_url", st)
        self.assertFalse(st["auto_cleaned"])
        self.assertEqual(st["resource_group"], "Demo-Group")

        with patch.object(app_module.task_executor, "submit") as sub_mock:
            del_res = self.client.post(
                f"/account/{cred.id}/vm/delete",
                headers={"X-CSRFToken": token, "Accept": "application/json", "X-Requested-With": "fetch"},
                data={"resource_group": "Demo-Group", "vm_name": "Demo-Group",
                      "expected_subscription": cred.subscription_id, "admin_password": "password"},
            )
            self.assertEqual(del_res.status_code, 202)
            self.assertTrue(del_res.get_json()["ok"])
            sub_mock.assert_called_once()

        # 3. Currency switch with convert_amounts=True converts balance & reserve proportionally (never unit-swap only)
        plan = app_module.get_or_create_plan(cred.id)
        plan.credit_balance = 90.74
        plan.balance_confirmed = True
        app_module.db.session.commit()

        planner._fx_cache.update(rates={"USD": 1.0, "GBP": 0.77, "JPY": 150.0}, source="fallback", ts=1e18)
        conv_res = self.client.post(
            f"/account/{cred.id}/plan",
            headers={"X-CSRFToken": token},
            json={"currency": "GBP", "convert_amounts": True},
        )
        self.assertEqual(conv_res.status_code, 200)
        conv_plan = conv_res.get_json()["plan"]
        self.assertEqual(conv_plan["currency"], "GBP")
        self.assertAlmostEqual(conv_plan["credit_balance"], round(90.74 * 0.77, 2), places=2)
        self.assertAlmostEqual(conv_plan["safety_reserve"], round(5.0 * 0.77, 2), places=2)
        self.assertAlmostEqual(conv_plan["public_ip_hourly_rate"], 0.0038, places=4)
        self.assertGreater(planner.spot_hourly_ceiling("JPY"), 30.0)

    def test_fleet_rg_cleanup_verification_billing_linkage_and_deploy_sub_cache(self):
        token = self.login()
        cred1 = app_module.Credential(
            account="Alpha-First", auth_type="device_token",
            client_id="ca", tenant_id="ta", subscription_id="sub-alpha",
        )
        cred2 = app_module.Credential(
            account="Zulu-Second", auth_type="device_token",
            client_id="cz", tenant_id="tz", subscription_id="sub-zulu",
        )
        cred1.set_client_secret("sa")
        cred2.set_client_secret("sz")
        app_module.db.session.add_all([cred1, cred2])
        app_module.db.session.commit()
        cred2_id = cred2.id

        # 1. Visiting cred2's /vm/create caches selected subscription in session for future /vm/create opens
        r_pick = self.client.get(f"/account/{cred2.id}/vm/create")
        self.assertEqual(r_pick.status_code, 200)
        r_reopen = self.client.get("/vm/create")
        self.assertEqual(r_reopen.status_code, 200)
        self.assertIn(f'data-credential-id="{cred2.id}"', r_reopen.get_data(as_text=True))

        # 2. function.delete_vm and fleet.delete_unattached_ip perform post-delete existence checks
        fake_res_client = MagicMock()
        fake_res_client.resource_groups.check_existence.return_value = True
        with patch.object(function, "ResourceManagementClient", return_value=fake_res_client):
            with self.assertRaises(RuntimeError):
                function.delete_vm("sub-zulu", object(), "Demo-Group")
        fake_res_client.resource_groups.check_existence.return_value = False
        with patch.object(function, "ResourceManagementClient", return_value=fake_res_client):
            del_msg = function.delete_vm("sub-zulu", object(), "Demo-Group")
        self.assertIn("check_existence=False", del_msg)

        fake_net = MagicMock()
        fake_net.public_ip_addresses.get.side_effect = [
            SimpleNamespace(ip_configuration=None, nat_gateway=None),
            fleet.ResourceNotFoundError("not found"),
        ]
        with patch.object(fleet, "NetworkManagementClient", return_value=fake_net):
            ip_msg = fleet.delete_unattached_ip("sub-zulu", object(), "Demo-Group", "ip-Demo-Group")
        self.assertIn("二次核验不存在", ip_msg)

        # 3. Fleet inventory renders resource group cleanup, unattached delete, and attached paid IP drop
        sig = app_module.vm_cache_signature(cred2)
        app_module._l2_cache_set(f"vms_v2:{cred2.id}", [{
            "name": "live-vm", "resource_group": "LiveRG", "location": "eastus",
            "size": "Standard_B2ats_v2", "power_state": "运行中",
            "public_ips": ["198.51.100.14"], "os_disk": {"name": "live-os", "size": 64, "sku": "Premium_LRS"},
        }], sig)
        app_module._l2_cache_set(f"inv:{cred2.id}", {
            "disks": [{"name": "live-os", "resource_group": "LiveRG", "location": "eastus", "size": 64, "sku": "Premium_LRS", "attached": True}],
            "ips": [
                {"name": "live-ip", "resource_group": "LiveRG", "location": "eastus", "address": "198.51.100.14", "version": "IPv4", "sku": "Standard", "allocation": "Static", "attached": True},
                {"name": "ip-Demo-Group", "resource_group": "Demo-Group", "location": "eastus", "address": "198.51.100.23", "version": "IPv4", "sku": "Standard", "allocation": "Static", "attached": False},
            ],
            "resource_groups": [
                {"name": "LiveRG", "location": "eastus", "state": "Succeeded"},
                {"name": "Demo-Group", "location": "eastus", "state": "Succeeded"},
            ],
            "errors": [],
        }, sig)

        inv_res = self.client.get(f"/account/{cred2.id}/inventory?cached=1")
        self.assertEqual(inv_res.status_code, 200)
        inv_json = inv_res.get_json()
        self.assertEqual(inv_json["orphan_rgs"], 1)
        self.assertIn("Demo-Group", inv_json["html"])
        self.assertIn("未发现 VM，可能包含其他资源", inv_json["html"])
        self.assertIn("卸载删 IP", inv_json["html"])
        self.assertNotIn("删整组清盘", inv_json["html"])
        self.assertEqual(inv_json["html"].count("/vm/delete"), 2)

        # 4. Executing delete_vm via run_operation prunes Demo-Group from cache, records op_audit & cleanup_impact
        op_id = app_module.create_operation_log(cred2, "删除资源组", "Demo-Group")
        with patch.object(app_module, "azure_credential", return_value=object()), \
             patch.object(function, "ResourceManagementClient", return_value=fake_res_client):
            app_module.run_operation(op_id, cred2.id, function.delete_vm, ("Demo-Group",))
        from flask import g
        g.pop("_login_user", None)

        op_row = app_module.OperationLog.query.get(op_id)
        self.assertEqual(op_row.status, "成功")
        self.assertIn("Demo-Group", op_row.detail)

        audit = app_module._load_op_audit(op_id)
        self.assertIsNotNone(audit)
        self.assertTrue(len(audit["steps"]) >= 3)
        self.assertIsNotNone(audit.get("billing_impact"))
        self.assertAlmostEqual(audit["billing_impact"]["saved_monthly"], round(0.005 * 730, 2), places=2)

        logs_html = self.client.get("/logs").get_data(as_text=True)
        self.assertIn("data-task-audit", logs_html)

        impact = app_module._load_cleanup_impact(cred2_id)
        self.assertIsNotNone(impact)
        with patch.object(app_module, "cached_cost_overview", return_value={
            "month_to_date": 3.65, "latest_daily_cost": 0.12, "peak_daily_cost": 0.12,
            "data_through": "2026-12-17", "peak_daily_date": "2026-12-17",
            "currency": "USD", "daily": [], "services": [], "resources": [],
            "warnings": [], "is_empty": False, "fetched_at": datetime.now(timezone.utc),
        }):
            cost_html = self.client.get(f"/account/{cred2_id}/costs/data?cached=1").get_json()["html"]
        self.assertIn("已核实删改与账单联动", cost_html)

    def test_receipt_persistence_early_ip_streaming_and_lookup(self):
        token = self.login()
        cred = app_module.Credential(
            account="ReceiptLiveSub", auth_type="device_token",
            client_id="c-live", tenant_id="t-live", subscription_id="sub-live-receipt",
        )
        cred.set_client_secret("s-live")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        cred_id = cred.id

        # 1. Submitting /vm/create persists encrypted receipt linked to log_id & billing metadata
        with patch.object(app_module.task_executor, "submit") as submit:
            res = self.client.post(
                f"/account/{cred_id}/vm/create",
                headers={"Accept": "application/json", "X-Requested-With": "fetch"},
                data={
                    "csrf_token": token,
                    "admin_password": "password",
                    "expected_subscription": "sub-live-receipt",
                    "tag": "live-ip-vm",
                    "location": "eastus",
                    "size": "Standard_B2ats_v2",
                    "count": "1",
                    "os": "Debian_13_X64",
                    "disk": "64",
                    "disk_type": "Premium_LRS",
                    "with_public_ip_present": "1",
                    "with_public_ip": "1",
                    "quote_monthly": "$3.65/月",
                    "balance_after": "月后余 $96.35",
                },
            )
        self.assertEqual(res.status_code, 202)
        rc = res.get_json()["receipts"][0]
        log_id = rc["log_id"]
        self.assertEqual(rc["subscription_account"], "ReceiptLiveSub")
        self.assertEqual(rc["quote_monthly"], "$3.65/月")

        # Raw SQLite api_cache must NOT contain plaintext password
        raw_row = app_module.db.engine.connect().execute(
            app_module.text("SELECT payload_json FROM api_cache WHERE key = :k"),
            {"k": f"deploy_receipts:{cred_id}"},
        ).fetchone()
        self.assertIsNotNone(raw_row)
        self.assertNotIn(rc["password"], raw_row[0])
        self.assertIn("password_enc", raw_row[0])

        # 2. Executing run_operation captures early ip_allocated mid-flight BEFORE VM finishes
        seen_midflight = {}
        fake_net = MagicMock()
        fake_net.virtual_networks.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="vnet1")
        fake_net.subnets.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="sub1")
        fake_net.network_security_groups.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="nsg1")
        fake_net.public_ip_addresses.begin_create_or_update.return_value.result.return_value = SimpleNamespace(
            id="pip1", ip_address="198.51.100.24"
        )
        fake_net.network_interfaces.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="nic1")

        def fake_vm_create(*_a, **_kw):
            mid = app_module._load_op_audit(log_id)
            seen_midflight.update(mid or {})
            return MagicMock()

        fake_compute = MagicMock()
        fake_compute.virtual_machines.begin_create_or_update.side_effect = fake_vm_create
        runner, *args = submit.call_args.args
        with patch.object(app_module, "azure_credential", return_value=object()), \
             patch.object(function, "create_resource_group"), \
             patch.object(function, "NetworkManagementClient", return_value=fake_net), \
             patch.object(function, "ComputeManagementClient", return_value=fake_compute):
            runner(*args)
        from flask import g
        g.pop("_login_user", None)

        self.assertEqual(seen_midflight.get("ipv4"), "198.51.100.24")
        self.assertEqual(seen_midflight.get("live_stage"), "vm_provisioning")

        status_res = self.client.get(f"/account/{cred_id}/vm/create/{log_id}/status").get_json()
        self.assertTrue(status_res["finished"])
        self.assertTrue(status_res["billing_bound"])
        self.assertEqual(status_res["ipv4"], "198.51.100.24")
        self.assertEqual(status_res["subscription_account"], "ReceiptLiveSub")
        self.assertGreaterEqual(len(status_res["steps"]), 5)

        # 3. Reloading /vm/create?receipt=<log_id> and /logs both let user find this VM receipt
        create_html = self.client.get(f"/account/{cred_id}/vm/create?receipt={log_id}").get_data(as_text=True)
        self.assertIn(f'data-open-receipt-id="{log_id}"', create_html)
        self.assertIn("receipt-reprint-btn", create_html)
        self.assertIn("recent-receipts-panel", create_html)
        self.assertNotIn(rc["password"], create_html)
        self.assertNotIn("password_enc", create_html)
        url = f"/account/{cred_id}/receipt/{log_id}/password"
        access = dict(csrf_token=token, expected_subscription="sub-live-receipt", password="wrong")
        self.assertEqual(self.client.post(url, data=access).status_code, 403)
        access["password"] = "password"
        self.assertEqual(self.client.post(url, data=access).get_json()["password"], rc["password"])
        self.assertIn("请妥善保存，将在七天后自动删除", create_html)
        self.assertIn("198.51.100.24", create_html)

        # 4. Expired receipt (> 7 days) is auto-purged while fresh receipt stays with remaining_days
        app_module._save_deploy_receipt(cred_id, {
            "log_id": 99999,
            "name": "old-expired-vm",
            "username": "olduser",
            "password": "OldPassword123!",
            "created_epoch": app_module.time.time() - (8 * 86400),
        })
        loaded_receipts = app_module._load_deploy_receipts(cred_id)
        self.assertEqual([r["log_id"] for r in loaded_receipts], [log_id])
        self.assertEqual(loaded_receipts[0]["remaining_days"], 7)

        logs_html = self.client.get(f"/logs?credential_id={cred_id}").get_data(as_text=True)
        self.assertIn(f"/account/{cred_id}/vm/create?receipt={log_id}", logs_html)
        self.assertIn("打印单", logs_html)

    def test_allocation_failed_triggers_pre_vm_cleanup_without_leaving_paid_ip(self):
        fake_net = MagicMock()
        fake_net.virtual_networks.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="v1")
        fake_net.subnets.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="s1")
        fake_net.network_security_groups.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="n1")
        fake_net.public_ip_addresses.begin_create_or_update.return_value.result.return_value = SimpleNamespace(
            id="p1", ip_address="198.51.100.25"
        )
        fake_net.network_interfaces.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="nic1")
        alloc_err = function.HttpResponseError(
            message="(AllocationFailed) Allocation failed. We do not have sufficient capacity for the requested VM size in this region."
        )
        fake_compute = MagicMock()
        fake_compute.virtual_machines.begin_create_or_update.side_effect = alloc_err

        with patch.object(function, "create_resource_group"), \
             patch.object(function, "NetworkManagementClient", return_value=fake_net), \
             patch.object(function, "ComputeManagementClient", return_value=fake_compute), \
             patch.object(function, "delete_vm") as rg_del:
            with self.assertRaises(RuntimeError) as ctx:
                app_module.create_vm_operation(
                    "sub-alloc", object(), "azure-mx", "eastus", "u", "pw",
                    "Standard_B2ats_v2", "Debian_13_X64", "", 64,
                )
        rg_del.assert_called_once_with("sub-alloc", unittest.mock.ANY, "azure-mx")
        self.assertIn("已自动清理本次新建的资源组 azure-mx", str(ctx.exception))
        self.assertIn("AllocationFailed", app_module._troubleshoot_hints(alloc_err))

    def test_zonal_vm_auto_fallback_and_stock_miss_annotations(self):
        # 1. Multi-zone region (e.g. mexicocentral) uses zone-redundant PIP & retries Zone 1 -> Zone 2
        zonal_sku = SimpleNamespace(
            resource_type="virtualMachines",
            name="Standard_B2ats_v2",
            location_info=[SimpleNamespace(location="mexicocentral", zones=["1", "2", "3"])],
            restrictions=[],
        )
        fake_net = MagicMock()
        fake_net.virtual_networks.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="v1")
        fake_net.subnets.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="s1")
        fake_net.network_security_groups.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="n1")
        fake_net.public_ip_addresses.begin_create_or_update.return_value.result.return_value = SimpleNamespace(
            id="p1", ip_address="198.51.100.26"
        )
        fake_net.network_interfaces.begin_create_or_update.return_value.result.return_value = SimpleNamespace(id="nic1")

        seen_vm_zones = []

        def fake_vm_create(_rg, _name, vm_params):
            z = list(vm_params.get("zones") or [])
            seen_vm_zones.append(z)
            if z == ["1"]:
                raise function.HttpResponseError(message="(AllocationFailed) Zone 1 full")
            return MagicMock()

        fake_compute = MagicMock()
        fake_compute.resource_skus.list.return_value = [zonal_sku]
        fake_compute.virtual_machines.begin_create_or_update.side_effect = fake_vm_create

        with patch.object(function, "NetworkManagementClient", return_value=fake_net), \
             patch.object(function, "ComputeManagementClient", return_value=fake_compute):
            result = function.create_or_update_vm(
                "sub-z", object(), "vm-mx", "mexicocentral", "u", "pw",
                "Standard_B2ats_v2", "Debian_13_X64", "", 64,
            )
        pip_payload = fake_net.public_ip_addresses.begin_create_or_update.call_args.args[2]
        self.assertEqual(pip_payload["zones"], ["1", "2", "3"])
        self.assertEqual(seen_vm_zones, [["1"], ["2"]])
        self.assertEqual(result["zone"], "2")

        # 2. Recording a stock miss marks /region-check & /scan-allowed-regions and generates alt_suggestions
        token = self.login()
        cred = app_module.Credential(
            account="MxSub", auth_type="device_token",
            client_id="c-mx", tenant_id="t-mx", subscription_id="sub-mx",
        )
        cred.set_client_secret("sec")
        app_module.db.session.add(cred)
        app_module.db.session.commit()
        cid = cred.id
        app_module._record_sku_stock_miss("mexicocentral", "Standard_B2ats_v2", spot=False, reason="AllocationFailed")
        fake_avail = {
            "location": "mexicocentral",
            "quotas": [{"name": "cores", "label": "cores", "current": 0, "limit": 6, "remaining": 6}],
            "skus": {
                "Standard_B2ats_v2": {"name": "Standard_B2ats_v2", "vcpus": 2, "memory_gb": 1, "arch": "x64", "available": True, "reason": "可用"},
                "Standard_B2pts_v2": {"name": "Standard_B2pts_v2", "vcpus": 2, "memory_gb": 1, "arch": "arm64", "available": True, "reason": "可用"},
                "Standard_D2as_v5": {"name": "Standard_D2as_v5", "vcpus": 2, "memory_gb": 8, "arch": "x64", "available": True, "reason": "可用"},
            },
        }
        sig = app_module.vm_cache_signature(cred)
        app_module._l2_cache_set(f"region:{cid}:mexicocentral", fake_avail, sig)
        app_module._planner_l2_save(
            app_module.planner.price_bundle_key("mexicocentral", "USD"),
            {"cheap": {"Standard_B2ats_v2": 0.013, "Standard_B2pts_v2": 0.011, "Standard_D2as_v5": 0.09}, "spot": {}},
        )
        rc = self.client.get(f"/account/{cid}/region-check?location=mexicocentral&cached=1").get_json()
        b2ats = next(s for s in rc["skus"] if s["name"] == "Standard_B2ats_v2")
        self.assertTrue(b2ats["stock_missed"])
        app_module._clear_sku_stock_miss("mexicocentral", "Standard_B2ats_v2", spot=False)
        rc2 = self.client.get(f"/account/{cid}/region-check?location=mexicocentral&cached=1").get_json()
        b2ats2 = next(s for s in rc2["skus"] if s["name"] == "Standard_B2ats_v2")
        self.assertFalse(b2ats2["stock_missed"])





