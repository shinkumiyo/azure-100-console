import re
from collections import defaultdict
from datetime import datetime, timezone
from math import ceil, isfinite
from urllib.parse import urlparse

import pacing
import requests


MANAGEMENT_ENDPOINT = "https://management.azure.com"
COST_API_VERSION = "2025-03-01"
REQUEST_TIMEOUT_SECONDS = 25
MAX_PAGES = 20


class CostManagementError(RuntimeError):
    def __init__(self, message, status_code=None, error_code=None, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.retry_after = retry_after


class CostManagementUnsupportedError(CostManagementError):
    pass


def _error_message(status_code):
    messages = {
        400: "当前订阅类型暂不支持该费用查询",
        401: "Azure 身份验证失败，请更新该管理账户的凭据",
        403: "费用读取权限不足，请为服务主体授予订阅范围的 Cost Management Reader 权限",
        404: "当前订阅暂不支持 Cost Management 费用数据",
        429: "Azure 费用接口请求过于频繁，请稍后重试",
    }
    if status_code and status_code >= 500:
        return "Azure 费用服务暂时不可用，请稍后重试"
    return messages.get(status_code, "Azure 费用查询失败，请稍后重试")


def _safe_error_details(response):
    try:
        payload = response.json()
    except ValueError:
        return None, ""
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return None, ""
    return error.get("code"), str(error.get("message") or "")


def _retry_after_seconds(response):
    value = response.headers.get("Retry-After")
    try:
        return max(1, ceil(float(value)))
    except (TypeError, ValueError):
        return None


def _validate_next_link(next_link):
    parsed = urlparse(next_link)
    if parsed.scheme != "https" or parsed.netloc.lower() != "management.azure.com":
        raise CostManagementError("Azure 费用接口返回了无效的分页地址")


def _post_dataset(session, url, token, body):
    headers = {
        "Authorization": "Bearer {}".format(token),
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    columns = []
    rows = []
    next_url = url
    for _ in range(MAX_PAGES):
        try:
            response = session.post(
                next_url,
                headers=headers,
                json=body,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as error:
            raise CostManagementError("无法连接 Azure 费用服务，请稍后重试") from error
        if response.status_code == 204:
            return columns, rows
        if not 200 <= response.status_code < 300:
            error_code, error_detail = _safe_error_details(response)
            error_class = CostManagementError
            message = _error_message(response.status_code)
            if response.status_code == 400 and (
                "cost management data is unavailable" in error_detail.lower()
                or "offer" in error_detail.lower() and "not supported" in error_detail.lower()
            ):
                error_class = CostManagementUnsupportedError
                message = "当前订阅报价不支持 Azure Cost Management 费用 API"
            raise error_class(
                message,
                status_code=response.status_code,
                error_code=error_code,
                retry_after=_retry_after_seconds(response) if response.status_code == 429 else None,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise CostManagementError("Azure 费用接口返回了无法解析的数据") from error
        properties = payload.get("properties", {}) if isinstance(payload, dict) else {}
        page_columns = properties.get("columns") or []
        if not columns:
            columns = [column.get("name", "") for column in page_columns]
        rows.extend(properties.get("rows") or [])
        next_url = properties.get("nextLink") or payload.get("nextLink")
        if not next_url:
            return columns, rows
        _validate_next_link(next_url)
    raise CostManagementError("Azure 费用明细分页过多，请缩小查询范围")


def _rows_as_dicts(columns, rows):
    return [
        {columns[index]: value for index, value in enumerate(row) if index < len(columns)}
        for row in rows
    ]


def _value(row, *names):
    normalized = {str(key).lower(): value for key, value in row.items()}
    for name in names:
        if name.lower() in normalized:
            return normalized[name.lower()]
    return None


def _number(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _cost(row):
    return _number(_value(row, "Cost", "PreTaxCost", "totalCost"))


def _format_usage_date(value):
    if value in (None, ""):
        return None
    text = str(value)
    if text.endswith(".0"):
        text = text[:-2]
    compact = text.replace("-", "")[:8]
    try:
        return datetime.strptime(compact, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return text[:10]


def _resource_parts(resource_id):
    if not resource_id:
        return None, None, None
    parts = [part for part in str(resource_id).split("/") if part]
    lowered = [part.lower() for part in parts]
    resource_group = None
    resource_type = None
    if "resourcegroups" in lowered:
        index = lowered.index("resourcegroups")
        if index + 1 < len(parts):
            resource_group = parts[index + 1]
    if "providers" in lowered:
        index = lowered.index("providers")
        provider = parts[index + 1:index + 2]
        type_parts = parts[index + 2:-1:2]
        if provider or type_parts:
            resource_type = "/".join(provider + type_parts)
    return parts[-1] if parts else str(resource_id), resource_group, resource_type


def _query_url(subscription_id, operation):
    return (
        "{}/subscriptions/{}/providers/Microsoft.CostManagement/{}?api-version={}"
        .format(MANAGEMENT_ENDPOINT, subscription_id, operation, COST_API_VERSION)
    )


def _query_actual_cost(session, subscription_id, token):
    aggregation = {"totalCost": {"name": "Cost", "function": "Sum"}}
    daily_body = {
        "type": "ActualCost",
        "timeframe": "MonthToDate",
        "dataset": {
            "granularity": "Daily",
            "aggregation": aggregation,
            "grouping": [
                {"type": "Dimension", "name": "ServiceName"},
            ],
        },
    }
    detail_body = {
        "type": "ActualCost",
        "timeframe": "MonthToDate",
        "dataset": {
            "granularity": "None",
            "aggregation": aggregation,
            "grouping": [
                {"type": "Dimension", "name": "ResourceId"},
                {"type": "Dimension", "name": "ServiceName"},
            ],
        },
    }
    url = _query_url(subscription_id, "query")
    daily_columns, daily_rows = _post_dataset(session, url, token, daily_body)
    daily = _rows_as_dicts(daily_columns, daily_rows)
    try:
        detail_columns, detail_rows = _post_dataset(session, url, token, detail_body)
    except CostManagementError as error:
        if error.status_code == 429:
            raise
        return daily, None
    return daily, _rows_as_dicts(detail_columns, detail_rows)


def _currency(*datasets):
    for dataset in datasets:
        for row in dataset:
            value = _value(row, "Currency", "BillingCurrency")
            if value:
                return str(value)
    return "USD"


def _daily_summary(rows):
    totals = defaultdict(float)
    for row in rows:
        date = _format_usage_date(_value(row, "UsageDate", "Date"))
        if date:
            totals[date] += _cost(row)
    return [{"date": date, "cost": totals[date]} for date in sorted(totals)]


_CORE_SERVICE_NAMES = frozenset(("virtual machines", "storage", "managed disks"))


def _daily_core_recovery(daily_totals, daily_core, today_iso=None):
    paid_dates = sorted(d for d, cost in daily_core.items() if cost > 0)
    if not paid_dates:
        return None
    last_paid = paid_dates[-1]
    today_str = today_iso or datetime.now(timezone.utc).date().isoformat()
    clean_dates = sorted(
        d for d, total in daily_totals.items()
        if d > last_paid and total > 0 and daily_core.get(d, 0) == 0
    )
    if not clean_dates or not any(d < today_str for d in clean_dates):
        return None
    return {
        "last_paid_date": last_paid,
        "recovered_since": clean_dates[0],
        "clean_through": clean_dates[-1],
    }


def _extract_daily_recovery(daily_rows, today_iso=None):
    has_service = any(
        isinstance(row, dict) and any(k.lower() == "servicename" for k in row)
        for row in (daily_rows or ())
    )
    if not has_service:
        return None
    totals = defaultdict(float)
    core = defaultdict(float)
    for row in daily_rows:
        date = _format_usage_date(_value(row, "UsageDate", "Date"))
        if not date:
            continue
        cost = _cost(row)
        totals[date] += cost
        service = str(_value(row, "ServiceName") or "").strip().lower()
        if service in _CORE_SERVICE_NAMES:
            core[date] += cost
    return _daily_core_recovery(totals, core, today_iso=today_iso)


def _line_chart_data(daily):
    items = [dict(item) for item in daily]
    costs = [item["cost"] for item in items]
    min_cost = min([0] + costs)
    max_cost = max([0] + costs)
    cost_range = max_cost - min_cost
    zero_ratio = (max_cost / cost_range) if cost_range else 0.5
    for item in items:
        item["chart_ratio"] = (
            round((max_cost - item["cost"]) / cost_range, 6)
            if cost_range else 0.5
        )
    return items, min_cost, max_cost, zero_ratio


def _bill_amount(amount):
    if amount and abs(amount) < 0.000001:
        return format(amount, ".3g")
    return f"{amount:.6f}".rstrip("0").rstrip(".")


_DUST_BANDWIDTH_RE = re.compile(r" · 带宽 (?:0(?:\.00\d*)?|[0-9]+(?:\.[0-9]+)?e-[0-9]+)(?=(?: · |（))")
_PAID_NOTE_OLD = "计算或磁盘已有费用，请核对收费资源与免费用量。"
_PAID_NOTE_NEW = "计算或磁盘已有费用，请核对收费资源与免费用量（第二年续约学生号若误扣双 P6 盘或免费机型，可尝试在门户取消订阅后重新激活）。"


def _hide_dust_bandwidth(summary):
    if not isinstance(summary, str):
        return summary
    return _DUST_BANDWIDTH_RE.sub("", summary)


def _backfill_evidence_status(ev, overview):
    if not isinstance(ev, dict):
        return None
    cleaned = {**ev, "summary": _hide_dust_bandwidth(ev.get("summary"))}
    if cleaned.get("status") == "paid_detected" and cleaned.get("note") == _PAID_NOTE_OLD:
        cleaned["note"] = _PAID_NOTE_NEW
    if cleaned.get("status"):
        return cleaned
    note = str(cleaned.get("note") or "")
    if "计算或磁盘已有费用" in note:
        status = "paid_detected"
    elif "计算和磁盘明细均为零" in note or "与免费抵扣相符" in note:
        services = overview.get("services") or []
        paid_net = any(
            (s.get("cost") or 0) > 0 and s.get("name") not in ("Virtual Machines", "Storage", "Managed Disks")
            for s in services if isinstance(s, dict)
        )
        status = "free_verified_in_bill" if (paid_net or (overview.get("month_to_date") or 0) > 0) else "inconclusive"
    else:
        status = "inconclusive"
    return {**cleaned, "status": status}


def overview_evidence(overview):
    if "evidence" in overview:
        return _backfill_evidence_status(overview["evidence"], overview)
    # Older snapshots store separate top-ten rankings, without service/resource pairs.
    services = overview.get("services") or []
    resources = overview.get("resources") or []
    if not services or len(services) >= 10 or len(resources) >= 10:
        return None
    values = {s["name"]: s.get("cost") for s in services}
    if values.get("Virtual Machines") != 0 or values.get("Storage") != 0:
        return None
    total = overview.get("month_to_date")
    if not isinstance(total, (int, float)) or not isfinite(total):
        return None
    for rows in (services, resources):
        if any(not isinstance(r.get("cost"), (int, float)) or not isfinite(r["cost"]) or r["cost"] < 0 for r in rows):
            return None
        if abs(sum(r["cost"] for r in rows) - total) > 1e-8:
            return None
    ip = sum(r["cost"] for r in resources if str(r.get("resource_type")).lower() == "microsoft.network/publicipaddresses")
    if not ip or ip != values.get("Virtual Network") or set(values) - {"Virtual Network", "Virtual Machines", "Storage", "Bandwidth"}:
        return None
    bandwidth = " · 带宽 " + _bill_amount(values["Bandwidth"]) if "Bandwidth" in values and abs(values["Bandwidth"]) >= 0.01 else ""
    return {
        "summary": f"VM 计算 0 · 存储 0 · 公网 IP {_bill_amount(ip)}{bandwidth}（{overview.get('currency') or 'USD'}）",
        "note": "服务汇总与免费抵扣相符，无法确认单台实例的免费资格或到期日。",
        "status": "free_verified_in_bill",
    }


def billing_evidence(lines, total, currency, daily_recovery=None):
    """Classify full billing rows before ranking. Never infer eligibility from missing rows."""
    amounts = defaultdict(float)
    adjusted = set()
    covered = 0.0
    for service, resource_id, raw, unit in lines:
        try:
            cost = float(raw)
        except (TypeError, ValueError):
            return None
        if not isfinite(cost) or (unit and unit != currency):
            return None
        service = str(service or "").strip().lower()
        kind = (_resource_parts(resource_id)[2] or "").lower()
        if service == "bandwidth":
            key = "带宽"
        elif service == "virtual machines" and kind == "microsoft.compute/virtualmachines":
            key = "VM 计算"
        elif service in ("storage", "managed disks") and kind == "microsoft.compute/disks":
            key = "托管盘"
        elif kind == "microsoft.network/publicipaddresses":
            key = "公网 IP"
        else:
            key = "其他"
        amounts[key] += cost
        covered += cost
        if cost < 0:
            adjusted.add(key)
    if not amounts or not isfinite(total) or abs(covered - total) > 0.000001:
        return None
    def label(key):
        if key not in amounts:
            return key + " 无明细"
        value = _bill_amount(amounts[key])
        return key + (" 净额 " if key in adjusted else " ") + value

    keys = ["VM 计算", "托管盘", "公网 IP"]
    keys.extend(
        k for k in ("带宽", "其他")
        if (k in adjusted) or (abs(amounts.get(k, 0)) >= 0.01 if k == "带宽" else bool(amounts.get(k)))
    )
    core = ("VM 计算", "托管盘")
    if any(amounts.get(k, 0) > 0 for k in core):
        if daily_recovery:
            last_paid = daily_recovery["last_paid_date"]
            recovered_since = daily_recovery["recovered_since"]
            return {
                "summary": " · ".join(label(k) for k in keys) + "（" + currency + "）",
                "note": f"本月截至 {last_paid} 曾产生计算或盘费，但自 {recovered_since} 起已恢复仅计网络费（计算与托管盘为 0），本月累计将在下月 1 日重置。",
                "status": "paid_recovered",
                "last_paid_date": last_paid,
                "recovered_since": recovered_since,
            }
        status = "paid_detected"
        note = "计算或磁盘已有费用，请核对收费资源与免费用量（第二年续约学生号若误扣双 P6 盘或免费机型，可尝试在门户取消订阅后重新激活）。"
    elif all(k in amounts and amounts[k] == 0 for k in core) and not adjusted:
        has_paid_network = (amounts.get("公网 IP", 0) > 0 or amounts.get("带宽", 0) > 0)
        status = "free_verified_in_bill" if has_paid_network else "inconclusive"
        note = "计算和磁盘明细均为零，与免费抵扣相符，不能据此确认资格或到期日。"
    else:
        status = "inconclusive"
        note = "缺少明细或存在调整，无法判断免费抵扣。"
    return {"summary": " · ".join(label(k) for k in keys) + "（" + currency + "）", "note": note, "status": status}


def _breakdowns(rows, total_cost):
    service_costs = defaultdict(float)
    resource_costs = defaultdict(float)
    resource_metadata = {}
    for row in rows:
        cost = _cost(row)
        service_name = str(_value(row, "ServiceName") or "其他服务")
        service_costs[service_name] += cost
        resource_id = _value(row, "ResourceId")
        name, resource_group, resource_type = _resource_parts(resource_id)
        if name:
            key = str(resource_id).lower()
            resource_costs[key] += cost
            resource_metadata[key] = {
                "name": name,
                "resource_group": resource_group or "—",
                "resource_type": resource_type or "其他资源",
            }

    def share(cost):
        return round(cost / total_cost * 100, 1) if total_cost > 0 else 0

    services = [
        {"name": name, "cost": cost, "share": share(cost)}
        for name, cost in sorted(service_costs.items(), key=lambda item: item[1], reverse=True)
    ]
    resources = []
    for key, cost in sorted(resource_costs.items(), key=lambda item: item[1], reverse=True):
        item = dict(resource_metadata[key])
        item.update(cost=cost, share=share(cost))
        resources.append(item)
    return services[:10], resources[:10]


def get_cost_overview(subscription_id, credential, session=None):
    """读取订阅本月费用；Credit 余额不属于 Cost Management 返回范围。"""
    token = credential.get_token("https://management.azure.com/.default").token
    request_session = session or pacing.BillingSession()
    daily_rows, detail_rows = _query_actual_cost(request_session, subscription_id, token)
    warnings = []
    if detail_rows is None:
        detail_rows = []
        warnings.append("费用汇总已加载，但当前订阅未返回服务和资源明细")
    daily = _daily_summary(daily_rows)
    month_to_date = sum(item["cost"] for item in daily)
    if not daily and detail_rows:
        month_to_date = sum(_cost(row) for row in detail_rows)
    peak_daily = max(daily, key=lambda item: item["cost"], default=None)
    chart_daily, chart_min_cost, chart_max_cost, chart_zero_ratio = (
        _line_chart_data(daily[-14:])
    )
    services, resources = _breakdowns(detail_rows, month_to_date)
    currency = _currency(daily_rows, detail_rows)
    lines = ((_value(row, "ServiceName"), _value(row, "ResourceId"),
              _value(row, "Cost", "PreTaxCost", "totalCost"), _value(row, "Currency"))
             for row in detail_rows)
    return {
        "evidence": billing_evidence(lines, month_to_date, currency, daily_recovery=_extract_daily_recovery(daily_rows)),
        "currency": currency,
        "month_to_date": month_to_date,
        "latest_daily_cost": daily[-1]["cost"] if daily else 0,
        "data_through": daily[-1]["date"] if daily else None,
        "peak_daily_cost": peak_daily["cost"] if peak_daily else 0,
        "peak_daily_date": peak_daily["date"] if peak_daily else None,
        "daily": chart_daily,
        "chart_min_cost": chart_min_cost,
        "chart_max_cost": chart_max_cost,
        "chart_zero_ratio": chart_zero_ratio,
        "services": services,
        "resources": resources,
        "warnings": warnings,
        "is_empty": not daily and not detail_rows,
        "fetched_at": datetime.now(timezone.utc),
    }


def get_consumption_usage_overview(subscription_id, credential, session=None):
    """Fallback for Azure for Students: read Month-to-Date usage via Microsoft.Consumption/usageDetails."""
    token = credential.get_token("https://management.azure.com/.default").token
    request_session = session or pacing.BillingSession()
    headers = {"Authorization": "Bearer {}".format(token), "Accept": "application/json"}
    month_prefix = datetime.now(timezone.utc).strftime("%Y-%m")
    next_url = (
        "{}/subscriptions/{}/providers/Microsoft.Consumption/usageDetails?api-version=2023-05-01&$top=1000"
        .format(MANAGEMENT_ENDPOINT, subscription_id)
    )

    daily_totals = defaultdict(float)
    daily_core = defaultdict(float)
    service_totals = defaultdict(float)
    resource_totals = defaultdict(float)
    resource_meta = {}
    lines = []
    currency = "USD"

    for _ in range(MAX_PAGES):
        response = request_session.get(next_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
        if not 200 <= response.status_code < 300:
            raise CostManagementError(
                _error_message(response.status_code),
                status_code=response.status_code,
            )
        payload = response.json()
        for item in payload.get("value") or []:
            props = item.get("properties") or {}
            usage_date = str(props.get("date") or "")[:10]
            if not usage_date.startswith(month_prefix):
                continue
            raw = props.get("costInBillingCurrency")
            if raw is None:
                raw = props.get("costInPricingCurrency")
            cost = _number(raw)
            currency = str(props.get("billingCurrencyCode") or currency)
            daily_totals[usage_date] += cost
            service_name = str(props.get("meterCategory") or props.get("consumedService") or "其他服务")
            if service_name.strip().lower() in _CORE_SERVICE_NAMES:
                daily_core[usage_date] += cost
            service_totals[service_name] += cost
            res_id = props.get("resourceId") or props.get("instanceName") or ""
            lines.append((service_name, res_id, raw, props.get("billingCurrencyCode")))
            if res_id:
                name, rg, rtype = _resource_parts(res_id)
                key = str(res_id).lower()
                resource_totals[key] += cost
                resource_meta[key] = {
                    "name": name or str(props.get("meterName") or res_id),
                    "resource_group": rg or str(props.get("resourceGroup") or "—"),
                    "resource_type": rtype or str(props.get("meterName") or props.get("consumedService") or "资源"),
                }
        next_url = payload.get("nextLink")
        if not next_url:
            break
        _validate_next_link(next_url)

    else:
        raise CostManagementError("Azure 用量明细分页过多，无法确认完整费用")
    daily = [{"date": d, "cost": c} for d, c in sorted(daily_totals.items())]
    month_to_date = sum(item["cost"] for item in daily)
    peak_daily = max(daily, key=lambda item: item["cost"], default=None)
    chart_daily, chart_min_cost, chart_max_cost, chart_zero_ratio = _line_chart_data(daily[-14:])

    def share(cost):
        return round(cost / month_to_date * 100, 1) if month_to_date > 0 else 0

    services = [
        {"name": name, "cost": cost, "share": share(cost)}
        for name, cost in sorted(service_totals.items(), key=lambda x: x[1], reverse=True)
    ][:10]
    resources = []
    for key, cost in sorted(resource_totals.items(), key=lambda x: x[1], reverse=True)[:10]:
        meta = dict(resource_meta[key])
        meta.update(cost=cost, share=share(cost))
        resources.append(meta)

    return {
        "evidence": billing_evidence(lines, month_to_date, currency, daily_recovery=_daily_core_recovery(daily_totals, daily_core)),
        "currency": currency,
        "month_to_date": month_to_date,
        "latest_daily_cost": daily[-1]["cost"] if daily else 0,
        "data_through": daily[-1]["date"] if daily else None,
        "peak_daily_cost": peak_daily["cost"] if peak_daily else 0,
        "peak_daily_date": peak_daily["date"] if peak_daily else None,
        "daily": chart_daily,
        "chart_min_cost": chart_min_cost,
        "chart_max_cost": chart_max_cost,
        "chart_zero_ratio": chart_zero_ratio,
        "services": services,
        "resources": resources,
        "warnings": ["已自动通过 Azure Consumption 明细接口读取学生订阅本月实际消费"],
        "is_empty": not daily and not services,
        "fetched_at": datetime.now(timezone.utc),
    }
