"""Microsoft Entra / Azure CLI Device Code login and MSAL token-cache credential."""
from datetime import datetime, timezone
import threading
import time
import uuid

from azure.core.credentials import AccessToken, TokenCredential
from azure.core.exceptions import ClientAuthenticationError
from azure.mgmt.resource import SubscriptionClient
import msal
import pacing
import requests


AZURE_CLI_CLIENT_ID = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
DEFAULT_MANAGEMENT_SCOPES = ["https://management.azure.com/user_impersonation"]
MFA_CLAIMS_CHALLENGE = '{"access_token":{"amr":{"essential":true,"values":["mfa"]}}}'
EDUCATION_GRANTS_URL = (
    "https://management.azure.com/providers/Microsoft.Education/grants"
    "?api-version=2021-12-01-preview&includeAllocatedBudget=True"
)
FLOW_TTL_SECONDS = 15 * 60

_device_flows = {}
_device_flows_lock = threading.Lock()


class MsalCacheCredential(TokenCredential):
    """Azure SDK TokenCredential backed by a serialized MSAL token cache."""

    def __init__(self, tenant_id, client_id, cache_json, on_cache_update=None):
        self.tenant_id = (tenant_id or "common").strip() or "common"
        self.client_id = (client_id or AZURE_CLI_CLIENT_ID).strip() or AZURE_CLI_CLIENT_ID
        self._on_cache_update = on_cache_update
        self._lock = threading.Lock()
        self._cache = msal.SerializableTokenCache()
        if cache_json:
            self._cache.deserialize(cache_json)
        self._pca = None

    def get_token(self, *scopes, **kwargs):
        requested_scopes = list(scopes) or list(DEFAULT_MANAGEMENT_SCOPES)
        with self._lock:
            if self._pca is None:
                if not list(self._cache.search(msal.TokenCache.CredentialType.ACCOUNT)):
                    raise ClientAuthenticationError("Azure 登录令牌缓存为空，请重新登录 Azure")
                self._pca = msal.PublicClientApplication(
                    self.client_id, authority=f"https://login.microsoftonline.com/{self.tenant_id}",
                    token_cache=self._cache)
            accounts = self._pca.get_accounts()
            if not accounts:
                raise ClientAuthenticationError("Azure 登录令牌缓存为空，请重新登录 Azure")

            target_account = accounts[0]
            result = self._pca.acquire_token_silent(
                requested_scopes,
                account=target_account,
                force_refresh=bool(kwargs.get("force_refresh", False)),
            )
            if not result and requested_scopes != DEFAULT_MANAGEMENT_SCOPES:
                result = self._pca.acquire_token_silent(
                    DEFAULT_MANAGEMENT_SCOPES,
                    account=target_account,
                )

            if self._cache.has_state_changed and self._on_cache_update:
                self._on_cache_update(self._cache.serialize())

            if not result or "access_token" not in result:
                detail = ""
                if isinstance(result, dict):
                    detail = result.get("error_description") or result.get("error") or ""
                raise ClientAuthenticationError(
                    f"Azure 登录令牌已过期或失效，请重新使用微软账号登录{': ' + detail if detail else ''}"
                )

            expires_on = int(result.get("expires_on") or (time.time() + int(result.get("expires_in", 3600))))
            return AccessToken(result["access_token"], expires_on)

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _prune_flows_locked(now):
    expired = [
        fid
        for fid, item in _device_flows.items()
        if now - item["created_at"] > FLOW_TTL_SECONDS
    ]
    for fid in expired:
        _device_flows.pop(fid, None)


def _extract_billing_ids(resource_id):
    if not resource_id:
        return None, None
    parts = resource_id.strip("/").split("/")
    ba = None
    bp = None
    for idx, part in enumerate(parts):
        low = part.lower()
        if low == "billingaccounts" and idx + 1 < len(parts):
            ba = parts[idx + 1]
        elif low == "billingprofiles" and idx + 1 < len(parts):
            bp = parts[idx + 1]
    return ba, bp


def _discover_mca_billing_credit(headers):
    """Fallback probe via Microsoft.Billing/billingAccounts & Consumption credits/lots when Education grants are empty."""
    try:
        ba_url = "https://management.azure.com/providers/Microsoft.Billing/billingAccounts?api-version=2020-05-01&expand=billingProfiles"
        ba_res = pacing.management.send(requests.get, ba_url, headers=headers, timeout=8)
        if ba_res.status_code != 200:
            return None
        accounts = ba_res.json().get("value") or []
    except Exception:
        return None

    candidates = []
    seen_profiles = set()
    for acct in accounts:
        props = acct.get("properties") or {}
        ba_name = acct.get("name") or _extract_billing_ids(acct.get("id"))[0]
        if not ba_name:
            continue
        profiles = (props.get("billingProfiles") or {}).get("value") or props.get("billingProfiles") or []
        if not isinstance(profiles, list):
            continue
        for prof in profiles:
            bp_name = prof.get("name") or _extract_billing_ids(prof.get("id"))[1]
            if not bp_name or (ba_name, bp_name) in seen_profiles:
                continue
            seen_profiles.add((ba_name, bp_name))
            if len(seen_profiles) > 3:
                break
            # Check Consumption lots first (includes expirationDate & remainingBalance)
            lots_url = (
                f"https://management.azure.com/providers/Microsoft.Billing/billingAccounts/{ba_name}"
                f"/billingProfiles/{bp_name}/providers/Microsoft.Consumption/lots?api-version=2023-05-01"
            )
            try:
                lots_res = pacing.management.send(requests.get, lots_url, headers=headers, timeout=8)
                if lots_res.status_code == 200:
                    for lot in lots_res.json().get("value") or []:
                        lp = lot.get("properties") or {}
                        rem_obj = lp.get("remainingBalance") or {}
                        orig_obj = lp.get("originalAmount") or {}
                        val = rem_obj.get("value")
                        if val is not None:
                            candidates.append({
                                "remaining_amount": float(val),
                                "allocated_amount": float(orig_obj["value"]) if orig_obj.get("value") is not None else None,
                                "currency": rem_obj.get("currency") or orig_obj.get("currency") or "USD",
                                "expiration_date": (lp.get("expirationDate") or "")[:10],
                                "source": "billing_lots",
                            })
            except Exception:
                pass
            if candidates:
                break
            # Try Consumption credits/balanceSummary on this billing profile
            sum_url = (
                f"https://management.azure.com/providers/Microsoft.Billing/billingAccounts/{ba_name}"
                f"/billingProfiles/{bp_name}/providers/Microsoft.Consumption/credits/balanceSummary?api-version=2023-05-01"
            )
            try:
                sum_res = pacing.management.send(requests.get, sum_url, headers=headers, timeout=8)
                if sum_res.status_code == 200:
                    bs = (sum_res.json().get("properties") or {}).get("balanceSummary") or {}
                    est = bs.get("estimatedBalance") or {}
                    cur = bs.get("currentBalance") or {}
                    val = est.get("value") if est.get("value") is not None else cur.get("value")
                    if val is not None:
                        candidates.append({
                            "remaining_amount": float(val),
                            "allocated_amount": None,
                            "currency": est.get("currency") or cur.get("currency") or "USD",
                            "expiration_date": "",
                            "source": "billing_credits",
                        })
            except Exception:
                pass
        if len(seen_profiles) > 3:
            break

    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        # Aggregate active USD lots if all entries share currency
        currencies = {c.get("currency") for c in candidates if c.get("currency")}
        if len(currencies) == 1:
            total_rem = round(sum(c["remaining_amount"] for c in candidates), 2)
            expiries = sorted(c["expiration_date"] for c in candidates if c.get("expiration_date"))
            return {
                "remaining_amount": total_rem,
                "allocated_amount": None,
                "currency": next(iter(currencies)),
                "expiration_date": expiries[0] if expiries else "",
                "source": candidates[0]["source"],
            }
    return None


def _grant_subscription_id(entry):
    props = entry.get("properties") or {}
    sub = str(props.get("subscriptionId") or "").strip()
    if sub:
        return sub
    rid = str(entry.get("id") or "").strip("/")
    if rid:
        parts = rid.split("/")
        for idx, part in enumerate(parts):
            if part.lower() == "subscriptions" and idx + 1 < len(parts):
                return parts[idx + 1]
    return ""


def discover_education_grant(credential, subscription_id=None):
    """Query Microsoft.Education/grants and MCA Billing credits/lots fallback for student balance."""
    try:
        token = credential.get_token("https://management.azure.com/.default").token
        headers = {"Authorization": f"Bearer {token}"}
        response = pacing.management.send(requests.get, 
            EDUCATION_GRANTS_URL,
            headers=headers,
            timeout=8,
        )
        items = (response.json().get("value") or []) if response.status_code == 200 else None
        if response.status_code != 200 or not items:
            mca = _discover_mca_billing_credit(headers)
            if mca and mca.get("remaining_amount") is not None:
                return {
                    "ok": True,
                    "remaining_amount": mca["remaining_amount"],
                    "subscription_id": subscription_id,
                    "allocated_amount": mca.get("allocated_amount"),
                    "current_balance": mca["remaining_amount"],
                    "currency": mca.get("currency") or "USD",
                    "effective_date": "",
                    "expiration_date": mca.get("expiration_date") or "",
                    "status": "Active",
                    "source": mca.get("source") or "billing_credits",
                }
            if response.status_code != 200:
                return {"ok": False, "status_code": response.status_code, "detail": "Microsoft.Education 与 Billing 接口均未返回可用余额数据（部分学生号受微软 Sponsorship 门户接口限制）"}
            return {"ok": False, "status_code": 200, "detail": "该账号未返回教育赠金 API 记录（属于 Sponsorship 官网独立查询通道），请点右侧「去微软官网查学生余额」核对或用下方已花金额反推"}

        raw_items = list(items)
        any_tagged = any(_grant_subscription_id(entry) for entry in raw_items)
        scoped_items = raw_items
        matched = raw_items
        if subscription_id:
            by_sub = [entry for entry in raw_items if _grant_subscription_id(entry).lower() == subscription_id.lower()]
            if by_sub:
                scoped_items = by_sub
                matched = by_sub
            elif any_tagged:
                scoped_items = []
                matched = []
            # If grants have no subscriptionId on any entry (billingProfile scope), keep raw_items as candidate.

        grant_count = len(scoped_items)
        has_inactive_history = any(
            str((entry.get("properties") or {}).get("status") or "").lower() != "active"
            for entry in scoped_items
        )

        if len(matched) > 1:
            active_only = [
                entry for entry in matched
                if str((entry.get("properties") or {}).get("status") or "").lower() == "active"
            ]
            if active_only:
                matched = active_only

        if len(matched) != 1:
            if not matched:
                mca = _discover_mca_billing_credit(headers)
                if mca and mca.get("remaining_amount") is not None:
                    return {
                        "ok": True,
                        "remaining_amount": mca["remaining_amount"],
                        "subscription_id": subscription_id,
                        "allocated_amount": mca.get("allocated_amount"),
                        "current_balance": mca["remaining_amount"],
                        "currency": mca.get("currency") or "USD",
                        "effective_date": "",
                        "expiration_date": mca.get("expiration_date") or "",
                        "status": "Active",
                        "source": mca.get("source") or "billing_credits",
                    }
            statuses = ",".join(
                str((e.get("properties") or {}).get("status") or "未知") for e in raw_items[:4]
            )
            candidates = []
            for idx, entry in enumerate(raw_items):
                ep = entry.get("properties") or {}
                rem_b = ep.get("remainingBudget") or {}
                alloc_b = ep.get("allocatedBudget") or ep.get("offerCap") or {}
                val = rem_b.get("value")
                if val is not None:
                    candidates.append({
                        "label": entry.get("name") or f"赠金 #{idx + 1}",
                        "subscription_id": _grant_subscription_id(entry),
                        "remaining_amount": float(val),
                        "allocated_amount": float(alloc_b["value"]) if alloc_b.get("value") is not None else None,
                        "currency": rem_b.get("currency") or alloc_b.get("currency") or "USD",
                        "expiration_date": (ep.get("expirationDate") or "")[:10],
                        "status": ep.get("status") or "未知",
                    })
            return {
                "ok": False,
                "detail": f"无法唯一匹配订阅赠金（接口共返回 {len(raw_items)} 条，匹配当前订阅 {len(matched)} 条，状态：{statuses}），请点选下方对应赠金或从微软门户核对。",
                "candidates": candidates,
            }
        grant_item = matched[0]
        props = grant_item.get("properties") or {}
        remaining = props.get("remainingBudget") or {}
        allocated = props.get("allocatedBudget") or {}
        offer_cap = props.get("offerCap") or {}
        rem_val = remaining.get("value")
        alloc_val = allocated.get("value") or offer_cap.get("value")
        current_balance = None
        currency = remaining.get("currency") or allocated.get("currency") or offer_cap.get("currency")

        ba, bp = _extract_billing_ids(grant_item.get("id"))
        if ba and bp:
            summary_url = (
                f"https://management.azure.com/providers/Microsoft.Billing/billingAccounts/{ba}"
                f"/billingProfiles/{bp}/providers/Microsoft.Consumption/credits/balanceSummary"
                "?api-version=2023-05-01"
            )
            try:
                summary_res = pacing.management.send(requests.get, summary_url, headers=headers, timeout=8)
                if summary_res.status_code == 200:
                    bs = (summary_res.json().get("properties") or {}).get("balanceSummary") or {}
                    est = (bs.get("estimatedBalance") or {}).get("value")
                    cur = (bs.get("currentBalance") or {}).get("value")
                    if est is not None:
                        rem_val = float(est)
                        currency = bs["estimatedBalance"].get("currency") or currency
                    if cur is not None:
                        current_balance = float(cur)
                        if rem_val is None:
                            currency = bs["currentBalance"].get("currency") or currency
            except Exception:
                pass
            if rem_val is None and current_balance is None:
                lots_url = (
                    f"https://management.azure.com/providers/Microsoft.Billing/billingAccounts/{ba}"
                    f"/billingProfiles/{bp}/providers/Microsoft.Consumption/lots?api-version=2023-05-01"
                )
                try:
                    lots_res = pacing.management.send(requests.get, lots_url, headers=headers, timeout=8)
                    if lots_res.status_code == 200:
                        for lot in lots_res.json().get("value") or []:
                            rem_obj = (lot.get("properties") or {}).get("remainingBalance") or {}
                            if rem_obj.get("value") is not None:
                                rem_val = float(rem_obj["value"])
                                currency = rem_obj.get("currency") or currency
                                break
                except Exception:
                    pass

        return {
            "ok": True,
            "remaining_amount": rem_val if rem_val is not None else current_balance,
            "subscription_id": _grant_subscription_id(grant_item) or subscription_id,
            "allocated_amount": alloc_val,
            "current_balance": current_balance,
            "currency": currency,
            "effective_date": (props.get("effectiveDate") or "")[:10],
            "expiration_date": (props.get("expirationDate") or "")[:10],
            "status": props.get("status"),
            "grant_count": grant_count,
            "has_inactive_history": has_inactive_history,
        }
    except Exception as error:
        return {"ok": False, "status_code": 0, "detail": str(error) or "查询教育赠金接口失败"}


def discover_allowed_locations(subscription_id, credential):
    """Inspect Azure Policy assignments (e.g. sys.regionrestriction) for allowed deployment regions."""
    try:
        token = credential.get_token("https://management.azure.com/.default").token
        url = (
            f"https://management.azure.com/subscriptions/{subscription_id}"
            "/providers/Microsoft.Authorization/policyAssignments?api-version=2022-06-01"
        )
        response = pacing.management.send(requests.get, 
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=8,
        )
        if response.status_code != 200:
            return []
        allowed_sets = []
        for item in response.json().get("value") or []:
            params = (item.get("properties") or {}).get("parameters") or {}
            loc_param = params.get("listOfAllowedLocations") or {}
            vals = loc_param.get("value")
            if isinstance(vals, list) and vals:
                cleaned = [str(v).strip().lower() for v in vals if str(v).strip()]
                if cleaned:
                    allowed_sets.append(cleaned)
        if not allowed_sets:
            return []
        # Preserve order of first policy while intersecting any additional location policies
        result = allowed_sets[0]
        for extra in allowed_sets[1:]:
            extra_set = set(extra)
            result = [loc for loc in result if loc in extra_set]
        return list(dict.fromkeys(result))
    except Exception:
        return []


def _discover_education_grant(credential):
    res = discover_education_grant(credential)
    return res if res and res.get("ok") else None


def _discover_subscriptions(cache_json):
    """Enumerate tenants and subscriptions visible to the signed-in user."""
    root_cred = MsalCacheCredential("common", AZURE_CLI_CLIENT_ID, cache_json)
    sub_client = SubscriptionClient(root_cred, **pacing.sdk_options())
    discovered = []
    seen_ids = set()

    def collect_with_client(client, fallback_tenant=""):
        for sub in client.subscriptions.list():
            sid = getattr(sub, "subscription_id", None)
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)
            policies = getattr(sub, "subscription_policies", None)
            quota_id = getattr(policies, "quota_id", "") or ""
            tenant_id = getattr(sub, "tenant_id", "") or fallback_tenant
            discovered.append({
                "subscription_id": sid,
                "display_name": getattr(sub, "display_name", "") or sid,
                "tenant_id": tenant_id,
                "state": str(getattr(sub, "state", "") or ""),
                "quota_id": quota_id,
                "is_student": "student" in quota_id.lower(),
            })

    try:
        collect_with_client(sub_client)
        try:
            tenants = list(sub_client.tenants.list())
        except Exception:
            tenants = []
        for tenant in tenants:
            tid = getattr(tenant, "tenant_id", None)
            if not tid:
                continue
            try:
                t_cred = MsalCacheCredential(tid, AZURE_CLI_CLIENT_ID, cache_json)
                t_client = SubscriptionClient(t_cred, **pacing.sdk_options())
                collect_with_client(t_client, fallback_tenant=tid)
                t_client.close()
            except Exception:
                continue
    finally:
        sub_client.close()

    grant_info = _discover_education_grant(root_cred)
    return discovered, grant_info


def _extract_mfa_state(token_result):
    """Inspect MSAL token claims to see if MFA authentication ('amr' contains 'mfa') occurred."""
    claims = (token_result or {}).get("id_token_claims") or {}
    amr = claims.get("amr")
    if isinstance(amr, (list, tuple)):
        vals = [str(item).lower() for item in amr]
        return vals, ("mfa" in vals or "multipleauthn" in vals)
    return [], None


def _run_device_flow_worker(flow_id, pca, flow, cache):
    try:
        result = pca.acquire_token_by_device_flow(flow)
        if not isinstance(result, dict) or "access_token" not in result:
            error_msg = (
                (result or {}).get("error_description")
                or (result or {}).get("error")
                or "登录未完成或已超时"
            )
            with _device_flows_lock:
                entry = _device_flows.get(flow_id)
                if entry:
                    entry["status"] = "failed"
                    entry["error"] = error_msg
            return

        amr_vals, has_mfa = _extract_mfa_state(result)
        cache_json = cache.serialize()
        accounts = pca.get_accounts()
        account_label = ""
        if accounts:
            account_label = accounts[0].get("username") or ""
        subscriptions, grant_info = _discover_subscriptions(cache_json)
        with _device_flows_lock:
            entry = _device_flows.get(flow_id)
            if entry:
                entry["status"] = "completed"
                entry["cache_json"] = cache_json
                entry["account_label"] = account_label
                entry["subscriptions"] = subscriptions
                entry["grant_info"] = grant_info
                entry["has_mfa"] = has_mfa
                entry["amr"] = amr_vals
                entry["completed_at"] = datetime.now(timezone.utc).isoformat()
    except Exception as error:
        with _device_flows_lock:
            entry = _device_flows.get(flow_id)
            if entry:
                entry["status"] = "failed"
                entry["error"] = str(error) or "Azure 登录流程失败"


def start_device_login(tenant_id="common", require_mfa=False):
    """Start an interactive Microsoft Device Code OAuth flow."""
    authority_tenant = (tenant_id or "common").strip() or "common"
    cache = msal.SerializableTokenCache()
    pca = msal.PublicClientApplication(
        AZURE_CLI_CLIENT_ID,
        authority=f"https://login.microsoftonline.com/{authority_tenant}",
        token_cache=cache,
        client_capabilities=["CP1"],
    )
    flow_kwargs = {"scopes": list(DEFAULT_MANAGEMENT_SCOPES)}
    if require_mfa:
        flow_kwargs["claims_challenge"] = MFA_CLAIMS_CHALLENGE
    flow = pca.initiate_device_flow(**flow_kwargs)
    if "user_code" not in flow:
        raise RuntimeError(flow.get("error_description") or "无法启动微软设备码登录")

    flow_id = uuid.uuid4().hex
    now = time.monotonic()
    with _device_flows_lock:
        _prune_flows_locked(now)
        _device_flows[flow_id] = {
            "flow_id": flow_id,
            "created_at": now,
            "status": "pending",
            "user_code": flow["user_code"],
            "verification_uri": flow.get("verification_uri") or "https://microsoft.com/devicelogin",
            "expires_in": int(flow.get("expires_in", 900)),
            "error": None,
            "account_label": "",
            "subscriptions": [],
            "grant_info": None,
            "has_mfa": None,
            "amr": [],
            "cache_json": None,
        }

    worker = threading.Thread(
        target=_run_device_flow_worker,
        args=(flow_id, pca, flow, cache),
        daemon=True,
    )
    worker.start()

    return {
        "flow_id": flow_id,
        "user_code": flow["user_code"],
        "verification_uri": flow.get("verification_uri") or "https://microsoft.com/devicelogin",
        "expires_in": int(flow.get("expires_in", 900)),
    }


def forget_device_login(flow_id):
    with _device_flows_lock:
        _device_flows.pop(flow_id, None)


def get_device_login_status(flow_id, include_secret_cache=False):
    with _device_flows_lock:
        _prune_flows_locked(time.monotonic())
        entry = _device_flows.get(flow_id)
        if not entry:
            return None
        payload = {
            "flow_id": entry["flow_id"],
            "status": entry["status"],
            "user_code": entry["user_code"],
            "verification_uri": entry["verification_uri"],
            "error": entry["error"],
            "account_label": entry["account_label"],
            "subscriptions": list(entry["subscriptions"]),
            "grant_info": entry["grant_info"],
            "has_mfa": entry.get("has_mfa"),
            "amr": list(entry.get("amr") or []),
        }
        if include_secret_cache:
            payload["cache_json"] = entry["cache_json"]
        return payload
