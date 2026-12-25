"""Extracted route handlers for Azure login import and planner simulation."""
import re
import time
from datetime import datetime
from math import isfinite

from flask import abort, jsonify, request, session
from flask_login import login_required

import azure_auth
import planner


def handle_azure_login_import(panel):
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict) or not isinstance(payload.get("flow_id"), str):
        abort(400)
    flow_id = (payload.get("flow_id") or "").strip()
    if flow_id not in session.get("azure_flows", ()):
        return jsonify(error="登录会话不存在或已过期，请重新发起"), 404
    selected = payload.get("subscriptions", [])
    if not isinstance(selected, list) or any(
        not isinstance(item, str)
        and (
            not isinstance(item, dict)
            or not isinstance(item.get("subscription_id"), str)
            or not isinstance(item.get("account", ""), str)
        )
        for item in selected
    ):
        abort(400)
    flow = azure_auth.get_device_login_status(flow_id, include_secret_cache=True)
    if flow is None or flow.get("status") != "completed" or not flow.get("cache_json"):
        return jsonify(error="微软账号登录尚未完成或已失效，请重试"), 400

    available_by_id = {sub["subscription_id"]: sub for sub in flow.get("subscriptions") or []}
    if not selected:
        selected = list(available_by_id.values())

    imported = []
    seen = set()
    for item in selected:
        grant_info = flow.get("grant_info") or {}
        sid = (item.get("subscription_id") if isinstance(item, dict) else str(item)).strip()
        sub_info = available_by_id.get(sid)
        if not sub_info or sid in seen:
            continue
        seen.add(sid)
        custom_name = (item.get("account") if isinstance(item, dict) else "") or ""
        account_label = (
            custom_name.strip()
            or f"{sub_info['display_name']} ({flow.get('account_label') or 'Azure'})"
        )[:120]
        tenant_id = sub_info.get("tenant_id") or "common"

        with panel.operation_lock:
            record = panel.Credential.query.filter(
                panel.db.func.lower(panel.Credential.subscription_id) == sid.lower()
            ).first()
            if record is None:
                record = panel.Credential(subscription_id=sid)
                panel.db.session.add(record)
            else:
                panel.ensure_account_idle(record.id)
            record.account = account_label
            record.auth_type = "device_token"
            record.client_id = azure_auth.AZURE_CLI_CLIENT_ID
            record.tenant_id = tenant_id
            record.set_client_secret(flow["cache_json"])
            panel.db.session.commit()
            panel.clear_cost_cache(record.id)
            panel.clear_vm_cache(record.id)
            panel.clear_inventory_cache(record.id)

        plan = panel.get_or_create_plan(record.id)
        try:
            panel.sync_allowed_locations_for_record(record, plan)
        except Exception:
            pass
        grant_curr = planner.normalize_currency(grant_info.get("currency")) if grant_info else "USD"
        if str(grant_info.get("subscription_id") or "").lower() != sid.lower():
            grant_info = {}
        if sub_info.get("is_student") or grant_info:
            plan.plan_type = "student_100"
            if grant_info and grant_info.get("currency"):
                panel.apply_plan_currency(plan, grant_curr)
            synced_amount = grant_info.get("remaining_amount")
            if synced_amount is not None:
                try:
                    value = float(synced_amount)
                    if not isfinite(value) or value < 0:
                        raise ValueError
                    plan.credit_balance = value
                    plan.balance_confirmed = True
                    plan.balance_updated_at = datetime.utcnow()
                except (TypeError, ValueError):
                    pass
            if grant_info.get("expiration_date") and not plan.reset_date:
                plan.reset_date = grant_info["expiration_date"]
            panel._apply_grant_history_metadata(plan, grant_info)
            panel.db.session.commit()
        imported.append({"id": record.id, "account": record.account, "subscription_id": sid})

    if not imported:
        return jsonify(error="未找到可导入的有效订阅"), 400
    session["azure_flows"] = [item for item in session.get("azure_flows", []) if item != flow_id]
    azure_auth.forget_device_login(flow_id)
    return jsonify(imported=imported, count=len(imported))


def handle_planner_simulate(panel):
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(error="无效请求"), 400
    credential_id = payload.get("credential_id")
    if not re.fullmatch(r"[0-9]{1,18}", str(credential_id or "")):
        return jsonify(error="请选择订阅"), 400
    record = panel.Credential.query.get_or_404(int(credential_id))
    plan = panel.plan_to_dict(panel.get_or_create_plan(record.id))

    simulated_items = payload.get("simulated_items") or []
    location = payload.get("location") or "eastasia"
    if not isinstance(location, str) or not re.fullmatch(r"[a-z0-9-]{1,48}", location):
        return jsonify(error="无效的区域"), 400
    if not isinstance(simulated_items, list) or len(simulated_items) > 32:
        return jsonify(error="最多试算 32 项配置"), 400
    for item in simulated_items:
        if not isinstance(item, dict):
            return jsonify(error="无效的试算配置"), 400
        item.setdefault("location", location)
        try:
            if (
                not re.fullmatch(r"[a-z0-9-]{1,48}", item["location"])
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", item.get("sku", "Standard_B1s"))
                or not isinstance(item.get("disk_type", ""), str)
                or not 1 <= int(item.get("count", 1)) <= 100
                or not 1 <= int(item.get("disk_gb", 64)) <= 32768
                or not 0 <= float(item.get("hours_per_day", 24)) <= 24
            ):
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            return jsonify(error="请核对试算机型、数量、磁盘和运行时间"), 400

    overrides = payload.get("plan_overrides")
    if isinstance(overrides, dict):
        for name, value in overrides.items():
            if name not in plan or name == "balance_updated_at":
                continue
            if isinstance(plan[name], (int, float)) and not isinstance(plan[name], bool):
                if type(value) not in (float, int) or not 0 <= value <= 1e9:
                    return jsonify(error="无效的试算参数"), 400
            elif type(value) is not type(plan[name]):
                return jsonify(error="无效的试算参数"), 400
            plan[name] = value

    vms = panel.cached_vm_list(record, time.monotonic(), panel.user_vm_cache_days() * panel.SECONDS_PER_DAY)
    inv = panel.cached_inventory_only(record)
    if payload.get("load_inventory") is True:
        if vms is None:
            try:
                vms = panel.get_cached_vm_list(record, panel.user_vm_cache_days())
            except Exception:
                pass
        if inv is None:
            try:
                inv = panel.get_cached_inventory(record)
            except Exception:
                pass
    inventory_warning = None
    if vms is None or inv is None:
        inventory_warning = "现有订阅资源尚未完整同步，仅按已知项目试算。"
    elif inv.get("errors"):
        inventory_warning = "部分附属资源读取受限，费用可能不完整。"
    vms = vms or []
    fetch_live = payload.get("fetch_live_prices", False) is True
    if fetch_live:
        with panel.refresh_lock:
            key = ("simulate-prices", record.id)
            now = time.monotonic()
            if panel.refresh_times.get(key, 0) > now:
                fetch_live = False
            else:
                panel.refresh_times[key] = now + 60
    regional = planner.regional_prices(vms, simulated_items, cache_only=(not fetch_live), currency_code=plan["currency"])
    live_prices = (regional or {}).get(location, {})
    bill_snap = panel.cached_actual_cost_snapshot(record)
    baseline = planner.analyze_subscription_cost(vms, inv, plan, regional=regional, bill_snapshot=bill_snap)
    projected = planner.analyze_subscription_cost(
        vms, inv, plan, simulated_items=simulated_items, regional=regional, bill_snapshot=bill_snap,
    )
    if inventory_warning:
        for result in (baseline, projected):
            planner.mark_incomplete(result, inventory_warning)
    return jsonify(
        baseline=baseline,
        projected=projected,
        live_prices=live_prices,
        inventory_complete=not inventory_warning,
    )


def register_routes(panel):
    @panel.app.route("/account/azure-login/import", methods=["POST"])
    @login_required
    def azure_login_import():
        return handle_azure_login_import(panel)

    @panel.app.route("/planner/simulate", methods=["POST"])
    @login_required
    def planner_simulate():
        return handle_planner_simulate(panel)
