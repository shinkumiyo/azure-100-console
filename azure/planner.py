"""Azure for Students $100 credit planner, free-pool accounting, and retail price lookup."""
from datetime import date, datetime, timedelta, timezone
import json
from threading import Lock
import time

import pacing
import requests


HOURS_PER_MONTH = 730.0
RETAIL_PRICES_URL = "https://prices.azure.com/api/retail/prices"
PRICE_CACHE_SECONDS = 24 * 3600

CURRENCY_META = {
    "USD": {"symbol": "$", "label": "USD ($)", "default_ip_hourly": 0.005, "default_disk_64": 5.28, "approx_fx": 1.0},
    "GBP": {"symbol": "£", "label": "GBP (£)", "default_ip_hourly": 0.0038, "default_disk_64": 4.05, "approx_fx": 0.77},
    "EUR": {"symbol": "€", "label": "EUR (€)", "default_ip_hourly": 0.0046, "default_disk_64": 4.85, "approx_fx": 0.92},
    "CAD": {"symbol": "CA$", "label": "CAD (CA$)", "default_ip_hourly": 0.0068, "default_disk_64": 7.20, "approx_fx": 1.36},
    "AUD": {"symbol": "A$", "label": "AUD (A$)", "default_ip_hourly": 0.0075, "default_disk_64": 8.00, "approx_fx": 1.52},
    "JPY": {"symbol": "¥", "label": "JPY (¥)", "default_ip_hourly": 0.75, "default_disk_64": 790.0, "approx_fx": 150.0},
    "HKD": {"symbol": "HK$", "label": "HKD (HK$)", "default_ip_hourly": 0.039, "default_disk_64": 41.2, "approx_fx": 7.8},
    "SGD": {"symbol": "S$", "label": "SGD (S$)", "default_ip_hourly": 0.0067, "default_disk_64": 7.10, "approx_fx": 1.35},
    "CNY": {"symbol": "¥", "label": "CNY (¥)", "default_ip_hourly": 0.036, "default_disk_64": 38.0, "approx_fx": 7.2},
}


def normalize_currency(code):
    """Normalize an ISO-4217 3-letter currency code, defaulting to USD."""
    raw = str(code or "").strip().upper()
    if len(raw) == 3 and raw.isalpha():
        return raw
    return "USD"


def currency_symbol(code):
    """Return display symbol for a currency code (e.g. $, £, €)."""
    curr = normalize_currency(code)
    meta = CURRENCY_META.get(curr)
    if meta:
        return meta["symbol"]
    return curr + " "


def default_currency_rates(code):
    """Return (public_ip_hourly_rate, disk_64_monthly_rate) reference defaults for a currency."""
    curr = normalize_currency(code)
    meta = CURRENCY_META.get(curr)
    if meta:
        return meta["default_ip_hourly"], meta["default_disk_64"]
    return 0.005, 5.28


def _approx_fx(code):
    curr = normalize_currency(code)
    meta = CURRENCY_META.get(curr)
    return float(meta["approx_fx"]) if meta else 1.0


FX_CACHE_SECONDS = 12 * 3600
FX_API_URL = "https://open.er-api.com/v6/latest/USD"
_fx_cache = {"rates": None, "source": "fallback", "ts": 0.0}


def fetch_fx_rates(use_network=False):
    """Return USD-based FX rates dict (live open.er-api when requested, cached 12h, else built-in fallback)."""
    now = time.monotonic()
    fallback = {k: float(v["approx_fx"]) for k, v in CURRENCY_META.items()}
    with _retail_price_lock:
        if _fx_cache["rates"] and now - _fx_cache["ts"] < FX_CACHE_SECONDS:
            return {"rates": dict(_fx_cache["rates"]), "source": _fx_cache["source"]}
        loader = _price_l2_loader
        saver = _price_l2_saver

    if loader is not None:
        persisted = loader("fx_rates_usd_v1", FX_CACHE_SECONDS)
        if isinstance(persisted, dict) and isinstance(persisted.get("rates"), dict):
            merged = {**fallback, **{str(k).upper(): float(v) for k, v in persisted["rates"].items() if isinstance(v, (int, float)) and v > 0}}
            with _retail_price_lock:
                _fx_cache.update(rates=merged, source=persisted.get("source") or "live", ts=persisted.get("_captured_mono", now))
            return {"rates": dict(merged), "source": _fx_cache["source"]}

    if use_network:
        try:
            res = requests.get(FX_API_URL, timeout=4)
            if res.status_code == 200:
                raw_rates = (res.json() or {}).get("rates") or {}
                live = {}
                for k, v in raw_rates.items():
                    code = str(k).strip().upper()
                    if len(code) == 3 and code.isalpha() and isinstance(v, (int, float)) and v > 0:
                        live[code] = float(v)
                if "USD" in live and "GBP" in live:
                    merged = {**fallback, **live, "USD": 1.0}
                    with _retail_price_lock:
                        _fx_cache.update(rates=merged, source="live", ts=now)
                    if saver is not None:
                        saver("fx_rates_usd_v1", {"rates": {c: merged[c] for c in CURRENCY_META if c in merged}, "source": "live"})
                    return {"rates": dict(merged), "source": "live"}
        except Exception:
            pass

    if loader is not None:
        stale = loader("fx_rates_usd_v1", 30 * 86400)
        if isinstance(stale, dict) and isinstance(stale.get("rates"), dict):
            merged = {**fallback, **{str(k).upper(): float(v) for k, v in stale["rates"].items() if isinstance(v, (int, float)) and v > 0}}
            return {"rates": merged, "source": "cached"}

    return {"rates": fallback, "source": "fallback"}


def fx_ratio(from_curr, to_curr, fx_rates=None):
    """Return multiplier to convert an amount from `from_curr` into `to_curr`."""
    c_from = normalize_currency(from_curr)
    c_to = normalize_currency(to_curr)
    if c_from == c_to:
        return 1.0
    rates = fx_rates or fetch_fx_rates(use_network=False).get("rates") or {}
    r_from = float(rates.get(c_from) or _approx_fx(c_from) or 1.0)
    r_to = float(rates.get(c_to) or _approx_fx(c_to) or 1.0)
    if r_from <= 0 or r_to <= 0:
        return 1.0
    return r_to / r_from


def spot_hourly_ceiling(currency_code, fx_rates=None):
    """Currency-aware Spot SKU hourly price cap equivalent to $0.35/h USD."""
    return round(0.35 * fx_ratio("USD", currency_code, fx_rates=fx_rates), 5)


def price_bundle_key(location, currency_code="USD"):
    """Build SQLite L2 cache key; preserve legacy bare key for USD."""
    curr = normalize_currency(currency_code)
    if curr == "USD":
        return f"prices_bundle_v2:{location}"
    return f"prices_bundle_v2:{curr}:{location}"


def _l1_region_key(location, currency_code="USD"):
    """Preserve legacy bare location L1 key for USD while isolating non-USD currencies."""
    curr = normalize_currency(currency_code)
    return location if curr == "USD" else (curr, location)


def _l1_sku_key(location, sku, currency_code="USD"):
    curr = normalize_currency(currency_code)
    return (location, sku) if curr == "USD" else (curr, location, sku)

# Primary curated catalog: strictly the 750h/mo free-tier eligible SKUs (highest ROI for Student $100).
SKU_CATALOG = {
    "Standard_B2ats_v2": {
        "label": "B2ats_v2（2核 1G · AMD x64 · 学生候选）",
        "vcpus": 2,
        "memory_gb": 1.0,
        "arch": "x64",
        "free_eligible": True,
        "default_hourly": 0.0108,
        "note": "AMD · 通用 Linux 环境",
    },
    "Standard_B2pts_v2": {
        "label": "B2pts_v2（2核 1G · ARM64 · 学生候选）",
        "vcpus": 2,
        "memory_gb": 1.0,
        "arch": "arm64",
        "free_eligible": True,
        "default_hourly": 0.0086,
        "note": "ARM · 需兼容 ARM64 镜像",
    },
    "Standard_B1s": {
        "label": "B1s（1核 1G · x64 · 学生候选）",
        "vcpus": 1,
        "memory_gb": 1.0,
        "arch": "x64",
        "free_eligible": True,
        "default_hourly": 0.0120,
        "note": "经典 1C1G 免费机型，部分新号受限可换 B2ats_v2",
    },
}

DEFAULT_DISK_MONTHLY_RATES = {
    32: 2.64,
    64: 5.28,
    128: 10.24,
    256: 19.71,
}

DEFAULT_DISK_TYPE_64_RATES = {
    "Premium_LRS": 5.28,
    "StandardSSD_LRS": 4.80,
    "Standard_LRS": 3.00,
}

DEFAULT_PLAN_SETTINGS = {
    "plan_type": "student_100",
    "currency": "USD",
    "credit_balance": 100.0,
    "reset_date": "",
    "enable_free_tier": True,
    "free_compute_hours": 750.0,
    "free_compute_skus": "Standard_B1s,Standard_B2ats_v2,Standard_B2pts_v2",
    "free_disks_count": 2,
    "free_disk_max_gb": 64,
    "public_ip_hourly_rate": 0.005,
    "disk_64_monthly_rate": 5.28,
    "extra_monthly_budget": 0.0,
    "safety_reserve": 5.0,
    "sku_rate_overrides": {},
}

_retail_price_cache = {}
_cheap_region_cache = {}
_spot_region_cache = {}
_retail_price_lock = Lock()
_price_l2_loader = None
_price_l2_saver = None


def configure_price_cache(loader=None, saver=None):
    """Attach optional persistent SQLite price cache callbacks."""
    global _price_l2_loader, _price_l2_saver
    with _retail_price_lock:
        _price_l2_loader = loader
        _price_l2_saver = saver


def default_disk_monthly_cost(size_gb, disk_64_monthly_rate=5.28):
    size = max(1, int(size_gb or 64))
    if size == 64:
        return float(disk_64_monthly_rate)
    if size in DEFAULT_DISK_MONTHLY_RATES:
        scale = float(disk_64_monthly_rate) / DEFAULT_DISK_MONTHLY_RATES[64]
        return round(DEFAULT_DISK_MONTHLY_RATES[size] * scale, 2)
    return round((float(disk_64_monthly_rate) / 64.0) * size, 2)


def _compute_billable(power_state):
    state = (power_state or "").strip()
    return state.lower().removeprefix("powerstate/") not in {"已停止并释放", "释放中", "deallocating", "deallocated", "hibernated (deallocated)"}


def fetch_retail_vm_prices(location, skus=None, currency_code="USD"):
    """Fetch live Linux Pay-As-You-Go VM hourly rates from Azure Retail Prices API."""
    target_skus = list(skus or SKU_CATALOG.keys())
    curr = normalize_currency(currency_code)
    now = time.monotonic()
    results = {}
    missing = []
    with _retail_price_lock:
        for sku in target_skus:
            cached = _retail_price_cache.get(_l1_sku_key(location, sku, curr))
            if cached and now - cached["ts"] < PRICE_CACHE_SECONDS:
                results[sku] = cached["price"]
            else:
                missing.append(sku)

    if not missing:
        return results

    # Batch up to 12 SKUs in a single OData query to minimize round trips.
    for start in range(0, len(missing), 12):
        batch = missing[start:start + 12]
        sku_clauses = " or ".join(f"armSkuName eq '{sku}'" for sku in batch)
        odata_filter = (
            f"serviceName eq 'Virtual Machines' and armRegionName eq '{location}' "
            f"and priceType eq 'Consumption' and ({sku_clauses})"
        )
        try:
            response = pacing.retail.send(requests.get, 
                RETAIL_PRICES_URL,
                params={"currencyCode": curr, "$filter": odata_filter},
                timeout=8,
            )
            if response.status_code != 200:
                continue
            items = response.json().get("Items") or []
            best_by_sku = {}
            for item in items:
                sku_name = item.get("armSkuName")
                product_name = (item.get("productName") or "").lower()
                meter_name = (item.get("meterName") or "").lower()
                unit = (item.get("unitOfMeasure") or "").lower()
                if not sku_name or "hour" not in unit:
                    continue
                if "windows" in product_name or "spot" in meter_name or "low priority" in meter_name:
                    continue
                price = float(item.get("retailPrice") or 0.0)
                if price <= 0:
                    continue
                if sku_name not in best_by_sku or price < best_by_sku[sku_name]:
                    best_by_sku[sku_name] = price
            with _retail_price_lock:
                for sku_name, price in best_by_sku.items():
                    _retail_price_cache[_l1_sku_key(location, sku_name, curr)] = {"price": price, "ts": now}
                    results[sku_name] = price
        except Exception:
            continue

    return results


def classify_sku_series(sku_name):
    """Return compact Azure VM family code ('B', 'D', 'E', 'F', 'A', 'L', 'N', 'Other') for clean filtering."""
    raw = str(sku_name or "").removeprefix("Standard_")
    if not raw:
        return "Other"
    head = raw[0].upper()
    if head in {"B", "D", "E", "F", "A", "L", "N"}:
        return head
    return "Other"


# Bound the number of locks even when arbitrary region names are supplied.
_bundle_locks = [Lock() for _ in range(32)]


def region_price_bundle(location, currency_code="USD"):
    return _fetch_region_price_bundle(location, currency_code)


def _fetch_region_price_bundle(location, currency_code="USD"):
    curr = normalize_currency(currency_code)
    with _bundle_locks[hash((curr, location)) % len(_bundle_locks)]:
        return _load_region_price_bundle(location, currency_code=curr)


def _load_region_price_bundle(location, currency_code="USD"):
    """Fetch ALL Linux PAYG & Spot prices in a single paginated OData sweep and cache both."""
    curr = normalize_currency(currency_code)
    l2_key = price_bundle_key(location, curr)
    now = time.monotonic()
    loader = None
    l1_key = _l1_region_key(location, curr)
    with _retail_price_lock:
        c_cheap = _cheap_region_cache.get(l1_key)
        c_spot = _spot_region_cache.get(l1_key)
        if c_cheap and c_spot and now - c_cheap["ts"] < PRICE_CACHE_SECONDS:
            return c_cheap["prices"], c_spot["prices"]
        loader = _price_l2_loader

    if loader is not None:
        persisted = loader(l2_key, PRICE_CACHE_SECONDS)
        if isinstance(persisted, dict) and ("cheap" in persisted or "spot" in persisted):
            now = persisted.get("_captured_mono", now)
            cheap_p = persisted.get("cheap") or {}
            spot_p = persisted.get("spot") or {}
            with _retail_price_lock:
                _cheap_region_cache[l1_key] = {"prices": cheap_p, "ts": now}
                _spot_region_cache[l1_key] = {"prices": spot_p, "ts": now}
                for sku_name in SKU_CATALOG:
                    if sku_name in cheap_p:
                        _retail_price_cache[_l1_sku_key(location, sku_name, curr)] = {"price": cheap_p[sku_name], "ts": now}
            return cheap_p, spot_p

    cheap_found = {}
    spot_found = {}
    url = RETAIL_PRICES_URL
    params = {
        "currencyCode": curr,
        "$filter": f"serviceName eq 'Virtual Machines' and armRegionName eq '{location}' and priceType eq 'Consumption'",
    }
    try:
        with requests.Session() as session:
            for _ in range(15):
                response = None
                for attempt in range(2):
                    try:
                        response = pacing.retail.send(session.get, url, params=params, timeout=10)
                        if response.status_code == 200 or attempt == 1:
                            break
                    except Exception:
                        if attempt == 1:
                            raise
                    time.sleep(0.4)
                if response is None or response.status_code != 200:
                    break
                payload = response.json()
                for item in payload.get("Items") or []:
                    sku_name = item.get("armSkuName")
                    product_name = (item.get("productName") or "").lower()
                    meter_name = (item.get("meterName") or "").lower()
                    unit = (item.get("unitOfMeasure") or "").lower()
                    if not sku_name or "hour" not in unit or "windows" in product_name or "low priority" in meter_name:
                        continue
                    price = float(item.get("retailPrice") or 0.0)
                    if price <= 0:
                        continue
                    if "spot" in meter_name:
                        if sku_name not in spot_found or price < spot_found[sku_name]:
                            spot_found[sku_name] = price
                    else:
                        if sku_name not in cheap_found or price < cheap_found[sku_name]:
                            cheap_found[sku_name] = price
                url = payload.get("NextPageLink")
                params = None
                if not url:
                    break
    except Exception:
        pass

    if cheap_found or spot_found:
        saver = None
        with _retail_price_lock:
            _cheap_region_cache[l1_key] = {"prices": cheap_found, "ts": now}
            _spot_region_cache[l1_key] = {"prices": spot_found, "ts": now}
            for sku_name in SKU_CATALOG:
                if sku_name in cheap_found:
                    _retail_price_cache[_l1_sku_key(location, sku_name, curr)] = {"price": cheap_found[sku_name], "ts": now}
            saver = _price_l2_saver
        if saver is not None:
            saver(l2_key, {"cheap": cheap_found, "spot": spot_found})
        return cheap_found, spot_found

    # Live retail fetch returned empty (e.g. network blip / 429); fall back to expired L2 snapshot cleanly.
    if loader is not None:
        stale = loader(l2_key, 30 * 86400)
        if isinstance(stale, dict) and ("cheap" in stale or "spot" in stale):
            cheap_p = stale.get("cheap") or {}
            spot_p = stale.get("spot") or {}
            if cheap_p or spot_p:
                brief_ts = now - PRICE_CACHE_SECONDS + 300
                with _retail_price_lock:
                    _cheap_region_cache[l1_key] = {"prices": cheap_p, "ts": brief_ts}
                    _spot_region_cache[l1_key] = {"prices": spot_p, "ts": brief_ts}
                    for sku_name in SKU_CATALOG:
                        if sku_name in cheap_p:
                            _retail_price_cache[_l1_sku_key(location, sku_name, curr)] = {"price": cheap_p[sku_name], "ts": brief_ts}
                return cheap_p, spot_p
    return cheap_found, spot_found


def fetch_cheap_region_prices(location, max_hourly=0.062, currency_code="USD"):
    """Fetch Linux Pay-As-You-Go VM SKUs in a region (pass max_hourly=None for full catalog prices)."""
    curr = normalize_currency(currency_code)
    cheap_found, _ = _fetch_region_price_bundle(location, currency_code=curr)
    if max_hourly is None:
        return dict(cheap_found)
    limit = max_hourly * _approx_fx(curr) if curr != "USD" else max_hourly
    return {k: v for k, v in cheap_found.items() if v <= limit}


def fetch_spot_region_prices(location, max_hourly=0.05, currency_code="USD"):
    """Fetch Linux Spot VM prices in a region (pass max_hourly=None for full Spot catalog prices)."""
    curr = normalize_currency(currency_code)
    _, spot_found = _fetch_region_price_bundle(location, currency_code=curr)
    if max_hourly is None:
        return dict(spot_found)
    limit = max_hourly * _approx_fx(curr) if curr != "USD" else max_hourly
    return {k: v for k, v in spot_found.items() if v <= limit}


def resolve_sku_hourly_rate(sku, overrides=None, live_prices=None, currency_code="USD"):
    overrides = overrides or {}
    if sku in overrides and overrides[sku] is not None:
        try:
            val = float(overrides[sku])
            if val >= 0:
                return val, "自定义"
        except (TypeError, ValueError):
            pass
    if live_prices and sku in live_prices:
        return float(live_prices[sku]), "Azure零售价"
    if sku in SKU_CATALOG:
        base = float(SKU_CATALOG[sku]["default_hourly"])
        curr = normalize_currency(currency_code)
        return (round(base * _approx_fx(curr), 5) if curr != "USD" else base), "参考价"
    return 0.0, "缺少单价"


def parse_free_skus(raw_value):
    if not raw_value:
        return set()
    return {item.strip() for item in str(raw_value).split(",") if item.strip()}


def parse_overrides(raw_json):
    if isinstance(raw_json, dict):
        return raw_json
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def regional_prices(vms, simulations=(), cache_only=False, currency_code="USD"):
    """Fetch each regional basket once. Spot and standard prices use separate meters."""
    curr = normalize_currency(currency_code)
    baskets = {}
    for item in [*vms, *simulations]:
        region = item.get("location")
        sku = item.get("sku") or item.get("size")
        if region and region != "-" and sku:
            baskets.setdefault(region, set()).add(sku)
    if cache_only:
        prices = {}
        loader = None
        now_mono = time.monotonic()
        with _retail_price_lock:
            loader = _price_l2_loader
            for region, skus in baskets.items():
                region_rates = {}
                def fresh(cache, key):
                    entry = cache.get(key)
                    return entry if entry and now_mono - entry["ts"] < PRICE_CACHE_SECONDS else {}
                c_cheap = fresh(_cheap_region_cache, _l1_region_key(region, curr)).get("prices") or {}
                for sku in skus:
                    if sku in c_cheap:
                        region_rates[sku] = c_cheap[sku]
                    elif fresh(_retail_price_cache, _l1_sku_key(region, sku, curr)):
                        region_rates[sku] = _retail_price_cache[_l1_sku_key(region, sku, curr)]["price"]
                prices[region] = region_rates
                c_spot = fresh(_spot_region_cache, _l1_region_key(region, curr)).get("prices")
                if c_spot:
                    prices[(region, "spot")] = dict(c_spot)
        # Hydrate any cache-missed region from persistent SQLite bundle without hitting the network
        if loader is not None:
            l2_for = lambda reg: (
                loader(price_bundle_key(reg, curr), PRICE_CACHE_SECONDS)
                or loader(price_bundle_key(reg, curr), 30 * 86400)
            )
            for region, skus in baskets.items():
                if not skus.issubset(prices[region]) or ((region, "spot") not in prices and any(v.get("use_spot") for v in [*vms, *simulations] if v.get("location") == region)):
                    persisted = l2_for(region)
                    if isinstance(persisted, dict):
                        cheap_p = persisted.get("cheap") or {}
                        spot_p = persisted.get("spot") or {}
                        with _retail_price_lock:
                            if cheap_p:
                                _cheap_region_cache[_l1_region_key(region, curr)] = {"prices": cheap_p, "ts": persisted.get("_captured_mono", now_mono)}
                            if spot_p:
                                _spot_region_cache[_l1_region_key(region, curr)] = {"prices": spot_p, "ts": persisted.get("_captured_mono", now_mono)}
                        if cheap_p:
                            prices[region].update({sku: cheap_p[sku] for sku in skus if sku in cheap_p})
                        if spot_p:
                            prices[(region, "spot")] = dict(spot_p)
        return prices
    if curr == "USD":
        prices = {region: fetch_retail_vm_prices(region, sorted(skus)) for region, skus in baskets.items()}
    else:
        prices = {region: fetch_retail_vm_prices(region, sorted(skus), currency_code=curr) for region, skus in baskets.items()}
    for region in {v.get("location") for v in [*vms, *simulations] if v.get("use_spot")}:
        if region in baskets:
            if curr == "USD":
                prices[(region, "spot")] = fetch_spot_region_prices(region, max_hourly=float("inf"))
            else:
                prices[(region, "spot")] = fetch_spot_region_prices(region, max_hourly=float("inf"), currency_code=curr)
    return prices


def _compute_pool_billing(vm_entries, free_pool_hours, free_skus, hours_factor=1.0):
    """Allocate monthly hours independently per eligible SKU and return total monthly compute USD & breakdown."""
    eligible_hours_used = 0.0
    free_hours_limit = max(0.0, float(free_pool_hours))
    total_compute_monthly = 0.0
    excess_hours = 0.0
    breakdown = []

    used_by_sku = dict.fromkeys(sorted(free_skus), 0.0)
    for entry in vm_entries:
        hours = float(entry["monthly_hours"]) * hours_factor
        hourly_rate = float(entry["hourly_rate"])
        if entry["is_free_sku"] and free_hours_limit > 0:
            remaining_free = max(0.0, free_hours_limit - used_by_sku[entry["sku"]])
            covered = min(hours, remaining_free)
            billed_hours = max(0.0, hours - covered)
            used_by_sku[entry["sku"]] += covered
            eligible_hours_used += covered
            excess_hours += billed_hours
        else:
            covered = 0.0
            billed_hours = hours
        cost = billed_hours * hourly_rate
        total_compute_monthly += cost
        breakdown.append({
            **entry,
            "effective_hours": round(hours, 1),
            "free_hours_covered": round(covered, 1),
            "billed_hours": round(billed_hours, 1),
            "monthly_compute_cost": round(cost, 2),
        })

    return {
        "total_monthly": total_compute_monthly,
        "free_hours_used": eligible_hours_used,
        "used_by_sku": used_by_sku,
        "excess_hours": excess_hours,
        "items": breakdown,
    }


def mark_incomplete(result, warning):
    result.update(verdict="unconfigured", verdict_badge="清单不完整",
                  headline=warning, verdict_text=warning,
                  runway_days=None, safe_runway_days=None, depletion_date=None,
                  projected_at_reset=None, extra_headroom_monthly=None, cycle_resource_cost=None,
                  cycle_extra_budget=None, cycle_available=None, incomplete=True)
    if warning not in result["warnings"]:
        result["warnings"].insert(0, warning)


def analyze_subscription_cost(vms, inventory, plan, simulated_items=None, live_prices=None, now=None, spot_prices=None, regional=None, baseline_daily=None, bill_snapshot=None):
    """Calculate detailed monthly/daily/hourly burn, free-tier pool usage, runway, and reset verdict."""
    now_utc = now or datetime.now(timezone.utc)
    currency = normalize_currency(plan.get("currency"))
    sym = currency_symbol(currency)
    default_ip_h, default_disk_m = default_currency_rates(currency)
    overrides = parse_overrides(plan.get("sku_rate_overrides"))
    enable_free = bool(plan.get("enable_free_tier", True))
    reset_date_str = (plan.get("reset_date") or "").strip()
    expiry = (plan.get("free_until") or "").strip()
    effective_expiry = expiry
    if effective_expiry and effective_expiry < now_utc.date().isoformat():
        enable_free = False
    free_compute_hours = float(plan.get("free_compute_hours", 750.0)) if enable_free else 0.0
    free_skus = parse_free_skus(plan.get("free_compute_skus")) if enable_free else set()
    free_disks_count = int(plan.get("free_disks_count", 2)) if enable_free else 0
    free_disk_max_gb = int(plan.get("free_disk_max_gb", 64)) if enable_free else 0
    ip_hourly = max(0.0, float(plan.get("public_ip_hourly_rate", default_ip_h)))
    disk_64_monthly = max(0.0, float(plan.get("disk_64_monthly_rate", default_disk_m)))
    extra_monthly = max(0.0, float(plan.get("extra_monthly_budget", 0.0)))
    safety_reserve = max(0.0, float(plan.get("safety_reserve", 5.0)))

    # 1. Build VM billing items (live + simulated)
    live_vm_entries = []
    running_count = 0
    stopped_count = 0
    for vm in vms or []:
        sku = vm.get("size") or "Standard_B1s"
        rates = regional.get(vm.get("location"), {}) if regional is not None else live_prices
        rate, rate_source = resolve_sku_hourly_rate(sku, overrides, rates, currency_code=currency)
        is_spot = vm.get("use_spot", False)
        if is_spot:
            spot = (regional or {}).get((vm.get("location"), "spot"), spot_prices or {})
            if sku in spot:
                rate, rate_source = spot[sku], "Spot 区域价"
            else:
                rate_source = "Spot 按需参考价" if rate_source != "缺少单价" else rate_source
        billable = _compute_billable(vm.get("power_state"))
        running = billable and vm.get("power_state") not in ("已停止", "停止中", "Stopped", "PowerState/stopped")
        if running:
            running_count += 1
        else:
            stopped_count += 1
        live_vm_entries.append({
            "name": vm.get("name", ""),
            "location": vm.get("location", ""),
            "sku": sku,
            "power_state": vm.get("power_state", "未知"),
            "running": running,
            "is_free_sku": sku in free_skus and not is_spot,
            "compute_billable": billable,
            "hourly_rate": rate,
            "rate_source": rate_source,
            "monthly_hours": HOURS_PER_MONTH if billable else 0.0,
            "full_monthly_hours": HOURS_PER_MONTH,
            "public_ips": vm.get("public_ips") or [],
            "simulated": False,
        })

    sim_vm_entries = []
    sim_disks = []
    sim_ip_count = 0
    for sim in simulated_items or []:
        sku = sim.get("sku") or "Standard_B1s"
        count = max(1, int(sim.get("count", 1)))
        hours_per_day = min(24.0, max(0.0, float(sim.get("hours_per_day", 24.0))))
        disk_gb = max(32, int(sim.get("disk_gb", 64)))
        disk_type = (sim.get("disk_type") or "Premium_LRS").strip()
        with_ip = bool(sim.get("with_public_ip", True))
        use_spot = bool(sim.get("use_spot", False))
        rates = regional.get(sim.get("location"), {}) if regional is not None else live_prices
        if use_spot:
            spot = (regional or {}).get((sim.get("location"), "spot"), spot_prices or {})
            if sku in spot:
                rate = float(spot[sku])
                rate_source = "Spot实时价"
            else:
                payg_rate, rate_source = resolve_sku_hourly_rate(sku, overrides, rates, currency_code=currency)
                rate = payg_rate
                rate_source = "Spot 按需参考价" if rate_source != "缺少单价" else rate_source
        else:
            rate, rate_source = resolve_sku_hourly_rate(sku, overrides, rates, currency_code=currency)
        monthly_hours = (hours_per_day / 24.0) * HOURS_PER_MONTH
        for idx in range(count):
            sim_vm_entries.append({
                "name": f"模拟-{'Spot-' if use_spot else ''}{sku} #{idx + 1}",
                "location": sim.get("location", ""),
                "sku": sku,
                "power_state": f"模拟({'Spot ' if use_spot else ''}{hours_per_day:g}h/天)",
                "running": hours_per_day > 0,
                "is_free_sku": (sku in free_skus) and (not use_spot),
                "hourly_rate": rate,
                "rate_source": rate_source,
                "monthly_hours": monthly_hours,
                "full_monthly_hours": monthly_hours,
                "public_ips": ["模拟公网IP"] if with_ip else [],
                "simulated": True,
            })
            sim_disks.append({
                "name": f"模拟盘-{disk_type}-{disk_gb}G",
                "size": disk_gb,
                "disk_type": disk_type,
                "attached": True,
                "simulated": True,
            })
            if with_ip:
                sim_ip_count += 1

    all_vm_entries = live_vm_entries + sim_vm_entries
    compute_result = _compute_pool_billing(all_vm_entries, free_compute_hours, free_skus)

    # Worst-case 24/7 across all existing (even currently stopped) + simulated VMs
    full_load_entries = [
        {**e, "monthly_hours": e["full_monthly_hours"]}
        for e in all_vm_entries
    ]
    full_load_compute = _compute_pool_billing(full_load_entries, free_compute_hours, free_skus)

    # 2. Disk pool: student free grant strictly covers 2x <=64GB Premium_LRS (P6) disks.
    inv_disks = list((inventory or {}).get("disks") or [])
    all_disks = [
        {
            "name": d.get("name", ""),
            "resource_group": d.get("resource_group", ""),
            "location": d.get("location", ""),
            "size": int(d.get("size") or 64),
            "disk_type": (d.get("sku") or d.get("disk_type") or "Premium_LRS").strip(),
            "attached": bool(d.get("attached", True)),
            "simulated": False,
        }
        for d in inv_disks
    ] + sim_disks

    errors = set((inventory or {}).get("errors") or [])
    missing_disks = inventory is None or "disks" in errors
    if missing_disks and vms:
        known = {d["name"].lower() for d in all_disks if not d["simulated"]}
        for vm in vms:
            disk = vm.get("os_disk") or {}
            name = disk.get("name")
            if name and name.lower() not in known and disk.get("size") and disk.get("sku"):
                all_disks.append({
                    "name": name, "resource_group": vm.get("resource_group", ""), "location": vm.get("location", ""),
                    "size": int(disk["size"]), "disk_type": disk["sku"],
                    "attached": True, "simulated": False,
                })
                known.add(name.lower())

    free_disks_used = 0
    total_disk_monthly = 0.0
    disk_savings = 0.0
    unattached_disk_count = 0
    unattached_disk_monthly = 0.0
    non_p6_paid_disks = 0
    disk_breakdown = []
    # Eligible <=64G attached Premium_LRS (P6) disks first
    sorted_disks = sorted(all_disks, key=lambda d: (d["disk_type"] != "Premium_LRS", not d["attached"], d["size"]))
    for d in sorted_disks:
        if not d["attached"]:
            unattached_disk_count += 1
        is_p6_eligible_type = d.get("disk_type", "Premium_LRS") == "Premium_LRS"
        eligible = enable_free and is_p6_eligible_type and free_disks_used < free_disks_count and 32 < d["size"] <= min(64, free_disk_max_gb)
        if is_p6_eligible_type:
            base_rate = disk_64_monthly
        else:
            usd_other = DEFAULT_DISK_TYPE_64_RATES.get(d["disk_type"], 5.28)
            base_rate = usd_other * (disk_64_monthly / 5.28) if disk_64_monthly > 0 else usd_other * _approx_fx(currency)
        disk_price = default_disk_monthly_cost(d["size"], base_rate)
        if eligible:
            disk_savings += disk_price
            free_disks_used += 1
            cost = 0.0
            note = f"命中 P6 64G 免额 ({sym}0)"
        else:
            if enable_free and not is_p6_eligible_type:
                non_p6_paid_disks += 1
            cost = disk_price
            note = "未挂载 · 孤儿盘扣费" if not d["attached"] else "超额 / 非免费规格计费"
        total_disk_monthly += cost
        if not d["attached"]:
            unattached_disk_monthly += cost
        if not d.get("simulated"):
            disk_breakdown.append({
                "name": d["name"] or "未命名磁盘",
                "resource_group": d.get("resource_group") or "",
                "location": d.get("location") or "",
                "size_gb": d["size"],
                "disk_type": d["disk_type"],
                "attached": d["attached"],
                "free_covered": bool(eligible),
                "monthly_cost": round(cost, 2),
                "billing_note": note,
            })

    # 3. Public IPv4 (Standard SKU: always billed when allocated; Public IPv6 is $0/mo;
    # attached Basic IPv4 defaults to $0 unless real Cost Management bill proves charges)
    inv_ips = list((inventory or {}).get("ips") or [])
    bill_ip_costs = {
        str(r.get("name") or "").strip().lower(): float(r.get("cost") or 0.0)
        for r in ((bill_snapshot or {}).get("resources") or [])
        if "publicipaddresses" in str(r.get("resource_type") or "").lower()
    }
    has_bill_ip_snapshot = bool(bill_snapshot and not bill_snapshot.get("is_empty") and (bill_snapshot.get("resources") is not None))
    ip_monthly_each = ip_hourly * HOURS_PER_MONTH
    ip_breakdown = []
    free_v4_addrs = set()
    if inventory is not None:
        def _ip_meta(ip):
            addr = str(ip.get("address") or "")
            is_v6 = str(ip.get("version") or "").lower() == "ipv6" or ":" in addr
            sku_val = str(ip.get("sku") or "Standard")
            alloc_val = str(ip.get("allocation") or "")
            attached = bool(ip.get("attached"))
            is_basic = sku_val.lower() == "basic"
            is_dynamic = alloc_val.lower() == "dynamic"
            is_released_dynamic = (not is_v6) and is_basic and is_dynamic and attached and addr in ("", "待分配", "-")
            ip_name_l = str(ip.get("name") or "").strip().lower()
            billed_in_bill = bill_ip_costs.get(ip_name_l)
            bill_charged_basic = is_basic and (billed_in_bill is not None and billed_in_bill > 0.0)
            basic_free = is_basic and attached and (not bill_charged_basic)
            free_now = is_v6 or is_released_dynamic or basic_free
            return addr, is_v6, sku_val, alloc_val, attached, is_basic, is_released_dynamic, bill_charged_basic, free_now

        billable_ips = [ip for ip in inv_ips if not _ip_meta(ip)[8]]
        live_ip_count = len(billable_ips)
        unattached_ip_count = sum(1 for ip in billable_ips if not ip.get("attached"))
        for ip in inv_ips:
            addr, is_v6, sku_val, alloc_val, attached, is_basic, is_released_dynamic, bill_charged_basic, free_now = _ip_meta(ip)
            if (not is_v6) and free_now and addr and addr not in ("待分配", "-"):
                free_v4_addrs.add(addr)
            if is_v6:
                note = f"IPv6 免费 ({sym}0)"
            elif not attached:
                note = "未挂载 · 孤儿 Basic IP 核对清理" if is_basic else "未挂载 · 孤儿 IP 持续计费"
            elif is_released_dynamic:
                note = f"Basic 动态 IPv4（已停机释放 · 免费 {sym}0）"
            elif bill_charged_basic:
                note = "Basic IPv4（账单实测已计费 · 同 Standard 口径）"
            elif is_basic:
                note = (
                    f"Basic IPv4（账单实测 {sym}0 · 已退役 SKU，不支持混用 IPv6）"
                    if has_bill_ip_snapshot else
                    f"Basic IPv4（免费 {sym}0 · 已退役 SKU，不支持混用 IPv6）"
                )
            else:
                note = "Standard/Static IPv4 计费"
            ip_breakdown.append({
                "name": ip.get("name") or addr or "公网 IP",
                "resource_group": ip.get("resource_group") or "",
                "location": ip.get("location") or "",
                "address": addr or "待分配",
                "version": "IPv6" if is_v6 else "IPv4",
                "sku": sku_val,
                "allocation": alloc_val,
                "attached": attached,
                "hourly_rate": 0.0 if free_now else round(ip_hourly, 4),
                "monthly_cost": 0.0 if free_now else round(ip_monthly_each, 2),
                "billing_note": note,
            })
        if "ips" in errors:
            known = {ip.get("address") for ip in billable_ips if ip.get("attached")}
            visible = {addr for vm in (vms or []) for addr in (vm.get("public_ips") or [])
                       if addr and ":" not in str(addr)}
            live_ip_count += len(visible - known)
            for addr in sorted(visible - known):
                ip_breakdown.append({
                    "name": addr, "resource_group": "", "location": "", "address": addr,
                    "version": "IPv4", "sku": "Standard", "attached": True,
                    "hourly_rate": round(ip_hourly, 4), "monthly_cost": round(ip_monthly_each, 2),
                    "billing_note": "随 VM 绑定 IPv4（IP 列表读取不完整）",
                })
    else:
        live_ip_count = 0
        for v in (vms or []):
            for addr in (v.get("public_ips") or []):
                is_v6 = ":" in str(addr)
                if not is_v6:
                    live_ip_count += 1
                ip_breakdown.append({
                    "name": f"{v.get('name', 'VM')} 公网 IP",
                    "resource_group": v.get("resource_group") or "",
                    "location": v.get("location") or "",
                    "address": str(addr),
                    "version": "IPv6" if is_v6 else "IPv4",
                    "sku": "Standard",
                    "attached": True,
                    "hourly_rate": 0.0 if is_v6 else round(ip_hourly, 4),
                    "monthly_cost": 0.0 if is_v6 else round(ip_monthly_each, 2),
                    "billing_note": f"IPv6 免费 ({sym}0)" if is_v6 else "随 VM 绑定 IPv4 计费",
                })
        unattached_ip_count = 0

    total_ip_count = live_ip_count + sim_ip_count
    total_ip_monthly = total_ip_count * ip_monthly_each
    unattached_ip_monthly = unattached_ip_count * ip_monthly_each

    for item in compute_result["items"]:
        ip_cnt = sum(
            1 for addr in (item.get("public_ips") or [])
            if ":" not in str(addr) and str(addr) not in free_v4_addrs
        )
        item["ip_count"] = ip_cnt
        item["ip_monthly_cost"] = round(ip_cnt * ip_monthly_each, 2)
        item["total_vm_monthly"] = round(item["monthly_compute_cost"] + item["ip_monthly_cost"], 2)

    # Stopped VMs that still retain billable Public IPv4s
    stopped_with_ip = sum(
        1 for v in live_vm_entries
        if not v["running"] and any(
            ":" not in str(addr) and str(addr) not in free_v4_addrs
            for addr in v["public_ips"]
        )
    )

    # 4. Totals & Runway
    monthly_burn = compute_result["total_monthly"] + total_disk_monthly + total_ip_monthly + extra_monthly
    daily_burn = monthly_burn / (HOURS_PER_MONTH / 24.0)
    hourly_burn = monthly_burn / HOURS_PER_MONTH
    full_load_monthly = full_load_compute["total_monthly"] + total_disk_monthly + total_ip_monthly + extra_monthly

    calibrated_balance = max(0.0, float(plan.get("credit_balance", 100.0)))
    updated_at_raw = plan.get("balance_updated_at")
    days_elapsed = 0.0
    if isinstance(updated_at_raw, datetime):
        src = updated_at_raw if updated_at_raw.tzinfo else updated_at_raw.replace(tzinfo=timezone.utc)
        days_elapsed = max(0.0, (now_utc - src).total_seconds() / 86400.0)
    # The last credit reading is a snapshot. Today's machines and prospective
    # AI allowance cannot establish charges incurred before this snapshot.
    estimated_remaining = calibrated_balance
    spendable_after_reserve = max(0.0, estimated_remaining - safety_reserve)

    # After the confirmed last free day, both compute and disk discounts end.
    days_left = None
    if enable_free and effective_expiry:
        try:
            days_left = (date.fromisoformat(effective_expiry) - now_utc.date()).days + 1
        except ValueError:
            days_left = None
    savings = sum(v["free_hours_covered"] * v["hourly_rate"] for v in compute_result["items"])
    extra_daily = (savings + disk_savings) * 24 / HOURS_PER_MONTH

    def forecast(days):
        paid_days = max(days - days_left, 0) if days_left is not None else 0
        return days * daily_burn + paid_days * extra_daily

    def runway(balance):
        if days_left is not None and balance >= days_left * daily_burn:
            paid_rate = daily_burn + extra_daily
            if paid_rate > 0:
                return round(days_left + (balance - days_left * daily_burn) / paid_rate, 1)
        return round(balance / daily_burn, 1) if daily_burn > 0 else None

    raw_runway_days = runway(estimated_remaining)
    safe_runway_days = runway(spendable_after_reserve)

    days_until_reset = None
    projected_at_reset = None
    target_monthly_cap = None
    extra_headroom_monthly = None
    depletion_date = None
    verdict = "unconfigured"
    verdict_badge = "未设重置日"
    headline = (f"安全可撑 {safe_runway_days} 天" if safe_runway_days is not None else "长期可撑")
    verdict_text = "可在成本规划中填写赠金到期日。"

    if reset_date_str:
        try:
            reset_dt = date.fromisoformat(reset_date_str)
            today_dt = now_utc.date()
            days_until_reset = max(0, (reset_dt - today_dt).days)
            projected_at_reset = round(estimated_remaining - forecast(days_until_reset), 2)
            if days_until_reset > 0:
                days_per_month = HOURS_PER_MONTH / 24.0
                target_monthly_cap = round((spendable_after_reserve / days_until_reset) * days_per_month, 2)
                extra_headroom_monthly = round(max(0.0, target_monthly_cap - forecast(days_until_reset) * days_per_month / days_until_reset), 2)

            if raw_runway_days is None or projected_at_reset >= safety_reserve:
                verdict = "safe"
                verdict_badge = "达标"
                headline = "已达标 · 可撑到重置日"
                headroom_note = (
                    f"，还可额外支配 {sym}{extra_headroom_monthly:.2f}/月"
                    if extra_headroom_monthly and extra_headroom_monthly >= 0.1
                    else ""
                )
                usable_at_reset = round(max(0.0, projected_at_reset - safety_reserve), 2)
                verdict_text = (
                    f"覆盖全部 {days_until_reset} 天周期，到期预计余 {sym}{projected_at_reset:.2f}"
                    f"（含 {sym}{safety_reserve:.2f} 安全预留，扣预留后实余 {sym}{usable_at_reset:.2f}{headroom_note}）"
                )
                depletion_date = None
            elif projected_at_reset >= 0:
                verdict = "tight"
                verdict_badge = "临界安全线"
                headline = "勉强达标 · 低于安全预留"
                verdict_text = (
                    f"能撑过 {days_until_reset} 天但到期仅余 {sym}{projected_at_reset:.2f}"
                    f"（低于 {sym}{safety_reserve:.2f} 安全线，建议勿再增开）"
                )
                if safe_runway_days is not None and safe_runway_days <= days_until_reset:
                    depletion_date = (now_utc + timedelta(days=safe_runway_days)).strftime("%Y-%m-%d")
            else:
                shortfall_days = max(1, int(round(days_until_reset - (raw_runway_days or 0))))
                verdict = "danger"
                verdict_badge = "超支 · 不达标"
                headline = f"不达标 · 仅撑 {raw_runway_days} 天"
                depletion_date = (now_utc + timedelta(days=raw_runway_days)).strftime("%Y-%m-%d")
                verdict_text = (
                    f"预计 {depletion_date} 耗尽，比重置日提前 {shortfall_days} 天"
                    f"（缺口 {sym}{abs(projected_at_reset):.2f}）"
                )
        except ValueError:
            pass
    elif raw_runway_days is not None and raw_runway_days <= 3650:
        depletion_date = (now_utc + timedelta(days=raw_runway_days)).strftime("%Y-%m-%d")

    warnings = []
    unpriced = sorted({v["sku"] for v in compute_result["items"]
                       if v["rate_source"] == "缺少单价" and v["billed_hours"] > 0})
    if unpriced:
        warnings.append("缺少单价，合计未包含以下机型的计算费：" + "、".join(unpriced))
    if missing_disks and vms:
        warnings.append("磁盘清单不完整，仅计入已知磁盘，实际费用可能更高。")
    if "ips" in errors:
        warnings.append("公网 IP 清单不完整，已补计实例可见的 IPv4，可能仍有未绑定地址。")
    if not plan.get("balance_updated_at") or plan.get("balance_confirmed") is False:
        warnings.append("余额尚未校准，请按门户实际剩余额度更新。")
    if days_elapsed >= 1 and plan.get("balance_confirmed"):
        warnings.append(f"余额距今 {int(days_elapsed)} 天，未扣除其间的消费，请更新余额后再分配预算。")
    if reset_date_str and days_until_reset == 0:
        verdict, verdict_badge = "danger", "已到期"
        headline = verdict_text = "赠金到期日已到，请核对续期及余额。"
        projected_at_reset = extra_headroom_monthly = None
    elif verdict == "safe" and (days_elapsed >= 1 or plan.get("balance_confirmed") is False or (enable_free and not effective_expiry)):
        verdict, verdict_badge = "unconfigured", "待核实"
        headline = "方案估算可覆盖周期，请先核对权益"
        verdict_text = "请核对剩余赠金与免费期限，实际账单可能高于估算。"
    if unpriced or errors.intersection({"ips", "disks"}) or (inventory is None and vms):
        verdict, verdict_badge = "unconfigured", "数据不完整"
        headline = verdict_text = "费用仅含已知项目，暂无法确认续航。"
        projected_at_reset = extra_headroom_monthly = depletion_date = None
        raw_runway_days = safe_runway_days = None
    ev = (bill_snapshot or {}).get("evidence") or {}
    ev_status = ev.get("status") or "none"
    ev_summary = ev.get("summary") or ""
    bill_data_through = (bill_snapshot or {}).get("data_through") or ""
    credit_effective_date = str(plan.get("credit_effective_date") or "").strip()
    grant_history_note = str(plan.get("grant_history_note") or "").strip()
    has_free_sku_running = any(v["compute_billable"] and v.get("is_free_sku") for v in live_vm_entries)
    bill_confirmed_zero = ev_status == "free_verified_in_bill"
    bill_paid_detected = ev_status == "paid_detected"
    bill_paid_recovered = ev_status == "paid_recovered"
    last_paid_date = str(ev.get("last_paid_date") or "").strip()
    recovered_since = str(ev.get("recovered_since") or "").strip()

    if any(v["compute_billable"] and not v["running"] for v in live_vm_entries):
        warnings.append("已关机但尚未释放的 VM 仍按分配时长计费。")
    if bill_paid_detected and enable_free:
        warnings.insert(0, "实际账单已出现计算或磁盘扣费（可能超出免费额度、已过首年免费期，或属第二年续约学生号误扣免费项目如双 P6 盘——常见做法是在 Azure 门户取消订阅后重新激活）；请核实后调整或关闭免费抵扣。")
    elif bill_paid_recovered and enable_free:
        warnings.append(f"本月截至 {last_paid_date or '此前'} 曾有计算或磁盘扣费，但自 {recovered_since or '近期'} 起已恢复免扣（下月 1 日累计重置）。")
    if enable_free and not effective_expiry:
        if bill_confirmed_zero and has_free_sku_running:
            bill_dt_txt = f"截至 {bill_data_through}" if bill_data_through else "近期账单"
            warnings.append(f"真实账单（{bill_dt_txt}）显示计算与磁盘均为 {sym}0，当前免费抵扣生效中；微软未开放免费到期日接口，请在上方核对并确认截止日。")
        else:
            warnings.append("免费资格未核实，当前按方案估算抵扣。请在 Azure 订阅概述中核对免费用量。")
    elif days_left is not None and days_left <= 30:
        warnings.append(f"免费权益将在 {effective_expiry} 到期（剩余 {max(0, days_left)} 天），续航预测已计入到期后费用。")
    if not enable_free:
        warnings.append("当前未抵扣免费权益。")

    if not enable_free:
        free_state = "disabled"
    elif bill_paid_detected:
        free_state = "bill_paid"
    elif bill_paid_recovered:
        free_state = "bill_recovered"
    elif effective_expiry and effective_expiry < now_utc.date().isoformat():
        free_state = "expired"
    elif effective_expiry:
        free_state = "confirmed_date"
    elif bill_confirmed_zero and has_free_sku_running:
        free_state = "bill_backed"
    else:
        free_state = "unverified"

    free_evidence = {
        "state": free_state,
        "credit_effective_date": credit_effective_date,
        "grant_history_note": grant_history_note,
        "bill_status": ev_status,
        "bill_confirmed_zero": bool(bill_confirmed_zero and has_free_sku_running),
        "bill_paid_detected": bill_paid_detected,
        "bill_paid_recovered": bill_paid_recovered,
        "bill_note": str(ev.get("note") or ""),
        "last_paid_date": last_paid_date,
        "recovered_since": recovered_since,
        "bill_data_through": bill_data_through,
        "bill_summary": ev_summary,
        "can_suggest_reset_date": bool(
            reset_date_str
            and not effective_expiry
            and enable_free
            and not bill_paid_detected
            and not bill_paid_recovered
            and grant_history_note != "renewed_grant"
        ),
    }
    if any(v["rate_source"] == "Spot 按需参考价" for v in all_vm_entries):
        warnings.append("缺少 Spot 报价，按普通实例价格试算。")
    if compute_result["excess_hours"] > 0:
        over_skus = sorted({
            item["sku"].replace("Standard_", "")
            for item in compute_result["items"]
            if item.get("is_free_sku") and item.get("billed_hours", 0) > 0
        })
        sku_hint = (
            f"{'、'.join(over_skus)} 同款共用 {int(free_compute_hours)}h/月免费池"
            if over_skus else f"部分机型（每种 {int(free_compute_hours)}h/月）"
        )
        warnings.append(
            f"{sku_hint}已超额 {compute_result['excess_hours']:.0f} 小时，"
            f"预计计算费 {sym}{compute_result['total_monthly']:.2f}/月（换开其他有余量的免费机型可省下此项）"
        )
    if unattached_ip_count > 0:
        warnings.append(f"存在 {unattached_ip_count} 个未绑定公网 IP，白白消耗 {sym}{unattached_ip_monthly:.2f}/月")
    if unattached_disk_count > 0:
        warnings.append(f"存在 {unattached_disk_count} 块未挂载磁盘，可能产生额外存储费用")
    if stopped_with_ip > 0:
        warnings.append(f"{stopped_with_ip} 台已关机 VM 仍保留公网 IP（关机不免 IP 和磁盘费）")
    if non_p6_paid_disks > 0 and free_disks_used < free_disks_count:
        warnings.append(f"有 {non_p6_paid_disks} 块非 P6 高级 SSD（如 S6/E6），目前尚有空闲 64G P6 免费名额，建议改用 P6 64G")
    elif enable_free and free_disks_count > 0 and len(all_disks) > free_disks_count:
        extra_paid_disks = len(all_disks) - free_disks_used
        if extra_paid_disks > 0:
            warnings.append(
                f"学生 2 块 64G P6 免费盘名额已用满，超出 {extra_paid_disks} 块盘按实际类型计费（第 3 台或 Spot 节点选 Standard HDD / 32G 更省钱）"
            )

    return {
        "currency": currency,
        "currency_symbol": sym,
        "hourly_burn": round(hourly_burn, 4),
        "daily_burn": round(daily_burn, 2),
        "monthly_burn": round(monthly_burn, 2),
        "full_load_monthly": round(full_load_monthly, 2),
        "compute_monthly": round(compute_result["total_monthly"], 2),
        "disk_monthly": round(total_disk_monthly, 2),
        "ip_monthly": round(total_ip_monthly, 2),
        "extra_monthly": round(extra_monthly, 2),
        "free_hours_limit": round(free_compute_hours * len(free_skus), 1),
        "hours_per_sku": free_compute_hours,
        "hours_by_sku": compute_result["used_by_sku"],
        "free_hours_used": round(compute_result["free_hours_used"], 1),
        "excess_hours": round(compute_result["excess_hours"], 1),
        "free_disks_limit": free_disks_count,
        "free_disks_used": free_disks_used,
        "total_disks_count": len(all_disks),
        "total_ip_count": total_ip_count,
        "unattached_ip_count": unattached_ip_count,
        "unattached_disk_count": unattached_disk_count,
        "running_vm_count": running_count,
        "stopped_vm_count": stopped_count,
        "calibrated_balance": round(calibrated_balance, 2),
        "estimated_remaining": round(estimated_remaining, 2),
        "estimated_burn_since_calibration": None,
        "resource_monthly": round(monthly_burn - extra_monthly, 2),
        "cycle_resource_cost": (round(forecast(days_until_reset) - extra_monthly * days_until_reset * 24 / HOURS_PER_MONTH, 2)
                                if projected_at_reset is not None else None),
        "cycle_extra_budget": (round(extra_monthly * days_until_reset * 24 / HOURS_PER_MONTH, 2)
                               if projected_at_reset is not None else None),
        "cycle_available": (round(projected_at_reset - safety_reserve, 2)
                            if projected_at_reset is not None and plan.get("balance_confirmed")
                            and days_elapsed < 1 and (not enable_free or effective_expiry) else None),
        "safety_reserve": round(safety_reserve, 2),
        "spendable_after_reserve": round(spendable_after_reserve, 2),
        "target_monthly_cap": target_monthly_cap,
        "extra_headroom_monthly": extra_headroom_monthly,
        "days_elapsed_since_calibration": round(days_elapsed, 1),
        "runway_days": raw_runway_days,
        "safe_runway_days": safe_runway_days,
        "depletion_date": depletion_date,
        "reset_date": reset_date_str,
        "free_until_effective": effective_expiry,
        "free_until_verified": False,  # A manually entered date is a planning assumption.
        "free_evidence": free_evidence,
        "days_until_reset": days_until_reset,
        "projected_at_reset": projected_at_reset,
        "verdict": verdict,
        "verdict_badge": verdict_badge,
        "headline": headline,
        "verdict_text": verdict_text,
        "incomplete": bool(unpriced or errors.intersection({"ips", "disks"}) or (inventory is None and vms)),
        "unpriced_skus": unpriced,
        "balance_confirmed": plan.get("balance_confirmed", False),
        "warnings": warnings,
        "vm_breakdown": compute_result["items"],
        "ip_breakdown": ip_breakdown,
        "disk_breakdown": disk_breakdown,
    }
