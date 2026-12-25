# coding:utf8
import pacing
from azure.core.exceptions import AzureError, HttpResponseError
from azure.mgmt.resource import ResourceManagementClient
from azure.mgmt.network import NetworkManagementClient
from azure.mgmt.compute import ComputeManagementClient
from azure.identity import ClientSecretCredential
import logging
import re
import threading
import time
import uuid


logger = logging.getLogger(__name__)
_deploy_progress_local = threading.local()


def _emit_deploy_progress(stage, label, **extra):
    cb = getattr(_deploy_progress_local, "cb", None)
    if callable(cb):
        try:
            cb(stage, label, extra)
        except Exception:
            pass

IMAGES = {
    "Debian_13_X64": {
        "display": "Debian 13 Trixie x64 Gen2（首选推荐）",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "13-gen2",
        "publisher": "Debian",
        "version": "latest",
        "offer": "debian-13",
    },
    "Debian_13_ARM64": {
        "display": "Debian 13 Trixie ARM64（首选推荐）",
        "os_family": "linux",
        "architecture": "arm64",
        "sku": "13-arm64",
        "publisher": "Debian",
        "version": "latest",
        "offer": "debian-13",
    },
    "Ubuntu_24_04_X64": {
        "display": "Ubuntu Server 24.04 LTS x64 Gen2",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "server",
        "publisher": "Canonical",
        "version": "latest",
        "offer": "ubuntu-24_04-lts",
    },
    "Ubuntu_24_04_ARM64": {
        "display": "Ubuntu Server 24.04 LTS ARM64 Gen2",
        "os_family": "linux",
        "architecture": "arm64",
        "sku": "server-arm64",
        "publisher": "Canonical",
        "version": "latest",
        "offer": "ubuntu-24_04-lts",
    },
    "Ubuntu_22_04_X64": {
        "display": "Ubuntu Server 22.04 LTS x64 Gen2（经典稳妥）",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "22_04-lts-gen2",
        "publisher": "Canonical",
        "version": "latest",
        "offer": "0001-com-ubuntu-server-jammy",
    },
    "Ubuntu_22_04_ARM64": {
        "display": "Ubuntu Server 22.04 LTS ARM64 Gen2",
        "os_family": "linux",
        "architecture": "arm64",
        "sku": "22_04-lts-arm64",
        "publisher": "Canonical",
        "version": "latest",
        "offer": "0001-com-ubuntu-server-jammy",
    },
    "Ubuntu_20_04_X64": {
        "display": "Ubuntu Server 20.04 LTS Focal x64 Gen2",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "20_04-lts-gen2",
        "publisher": "Canonical",
        "version": "latest",
        "offer": "0001-com-ubuntu-server-focal",
    },
    "Rocky_9_X64": {
        "display": "Rocky Linux 9 x64 Gen2（RHEL 兼容）",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "9-base",
        "publisher": "resf",
        "version": "latest",
        "offer": "rockylinux-x86_64",
    },
    "Rocky_9_ARM64": {
        "display": "Rocky Linux 9 ARM64（RHEL 兼容）",
        "os_family": "linux",
        "architecture": "arm64",
        "sku": "rockylinux-aarch64-9",
        "publisher": "resf",
        "version": "latest",
        "offer": "rockylinux-aarch64",
    },
    "AlmaLinux_9_X64": {
        "display": "AlmaLinux 9 x64 Gen2（RHEL 兼容）",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "9-gen2",
        "publisher": "almalinux",
        "version": "latest",
        "offer": "almalinux-x86_64",
    },
    "openSUSE_15_6_X64": {
        "display": "openSUSE Leap 15 x64 Gen2",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "gen2",
        "publisher": "SUSE",
        "version": "latest",
        "offer": "openSUSE-leap",
    },
    "WinData_2025_Small": {
        "display": "Windows Server 2025 Datacenter（精简盘 · 适配 64G 免费盘）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2025-datacenter-smalldisk",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
    },
    "WinData_2022": {
        "display": "Windows Server 2022 Datacenter Gen2（精简盘 · 适配 64G 免费盘）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2022-Datacenter-smalldisk-g2",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
    },
    "WinData_2019_Small": {
        "display": "Windows Server 2019 Datacenter Gen2（精简盘 · 适配 64G 免费盘）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2019-datacenter-smalldisk-g2",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
    },
    "WinData_2016_Small": {
        "display": "Windows Server 2016 Datacenter（精简盘 · 低内存 64G 推荐）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2016-datacenter-smalldisk",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
    },
    "WinData_2025": {
        "display": "Windows Server 2025 Datacenter Gen2（标准 128G+ · 适合大鸡）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2025-datacenter-g2",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
        "min_disk_gb": 128,
    },
    "WinData_2022_Full": {
        "display": "Windows Server 2022 Datacenter Gen2（标准 128G+）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2022-datacenter-g2",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
        "min_disk_gb": 128,
    },
    "WinData_2019": {
        "display": "Windows Server 2019 Datacenter Gen2（标准 128G+）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "2019-datacenter-gensecond",
        "publisher": "MicrosoftWindowsServer",
        "version": "latest",
        "offer": "WindowsServer",
        "min_disk_gb": 128,
    },
    "Win11_24H2_Pro": {
        "display": "Windows 11 Pro 24H2 专业桌面版（128G+ · Spot 大鸡推荐）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "win11-24h2-pro",
        "publisher": "MicrosoftWindowsDesktop",
        "version": "latest",
        "offer": "windows-11",
        "min_disk_gb": 128,
    },
    "Win11_24H2_Ent": {
        "display": "Windows 11 Enterprise 24H2 企业桌面版（128G+ · Spot 大鸡）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "win11-24h2-ent",
        "publisher": "microsoftwindowsdesktop",
        "version": "latest",
        "offer": "windows-11",
        "min_disk_gb": 128,
    },
    "Win10_22H2_Pro": {
        "display": "Windows 10 Pro 22H2 Gen2 专业桌面版（128G+ · Spot 桌面）",
        "os_family": "windows",
        "architecture": "x64",
        "sku": "win10-22h2-pro-g2",
        "publisher": "MicrosoftWindowsDesktop",
        "version": "latest",
        "offer": "Windows-10",
        "min_disk_gb": 128,
    },
    # Legacy Debian 12 keys retained only for backward API/test compatibility; hidden from UI.
    "Debian_12_X64": {
        "display": "Debian 12 Bookworm x64 Gen2",
        "os_family": "linux",
        "architecture": "x64",
        "sku": "12-gen2",
        "publisher": "Debian",
        "version": "latest",
        "offer": "debian-12",
        "hidden": True,
    },
    "Debian_12_ARM64": {
        "display": "Debian 12 Bookworm ARM64",
        "os_family": "linux",
        "architecture": "arm64",
        "sku": "12-arm64",
        "publisher": "Debian",
        "version": "latest",
        "offer": "debian-12",
        "hidden": True,
    },
}

SIZE_ARCHITECTURES = {
    "Standard_B1s": "x64",
    "Standard_B1ls": "x64",
    "Standard_B1ms": "x64",
    "Standard_B2s": "x64",
    "Standard_B2ts_v2": "x64",
    "Standard_B2ats_v2": "x64",
    "Standard_B2pts_v2": "arm64",
    "Standard_B2pls_v2": "arm64",
    "Standard_B2als_v2": "x64",
    "Standard_B2ls_v2": "x64",
    "Standard_A1_v2": "x64",
    "Standard_D2pls_v5": "arm64",
    "Standard_D2ls_v5": "x64",
    "Standard_D2as_v5": "x64",
    "Standard_D2als_v6": "x64",
    "Standard_D2ads_v5": "x64",
    "Standard_D2s_v5": "x64",
    "Standard_B2ms": "x64",
}

RESTRICTION_REASON_LABELS = {
    "NotAvailableForSubscription": "当前订阅不可用",
    "QuotaId": "订阅类型受限",
}


def infer_size_architecture(size):
    """Return known architecture ('x64' or 'arm64') from table or Azure SKU naming."""
    if not size:
        return None
    if size in SIZE_ARCHITECTURES:
        return SIZE_ARCHITECTURES[size]
    # Azure ARM64 VMs include 'p' right after the vCPU digits (e.g. D2ps_v5, D2pls_v6, B2pts_v2, E4pds_v5)
    if re.search(r"_[A-Za-z]*\d+[a-z]*p[a-z]*_", size) or re.search(r"_[A-Za-z]*\d+p", size):
        return "arm64"
    if size.startswith("Standard_"):
        return "x64"
    return None


def is_size_image_compatible(size, image, known_arch=None):
    size_arch = known_arch or infer_size_architecture(size)
    return size_arch == IMAGES.get(image, {}).get("architecture")


def image_reference(image):
    return {
        key: IMAGES[image][key]
        for key in ("publisher", "offer", "sku", "version")
    }


def create_credential_object(tenant_id, client_id, client_secret):
    return ClientSecretCredential(
        tenant_id=tenant_id,
        client_id=client_id,
        client_secret=client_secret,
    )


def validate_credential(subscription_id, credential):
    """通过一次只读请求验证身份信息和订阅访问权限。"""
    resource_client = ResourceManagementClient(credential, subscription_id, **pacing.sdk_options())
    next(iter(resource_client.resource_groups.list()), None)


def protected_group(name):
    return (name or "").strip().casefold() == "networkwatcherrg"


def create_resource_group(subscription_id, credential, tag, location):
    if protected_group(tag):
        raise ValueError("请勿使用 Azure 网络监控资源组名称")
    client = ResourceManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        if client.resource_groups.check_existence(tag):
            raise RuntimeError(f"资源组 {tag} 已存在，已停止创建。请使用新名称。")
        client.resource_groups.create_or_update(tag, {"location": location})
    finally:
        client.close()


def parse_nsg_ports(ports_spec):
    """Parse None/'all'/'*' or comma/space-separated ports/ranges (e.g. '22,80,8000-9000')."""
    if ports_spec is None:
        return None
    if isinstance(ports_spec, (list, tuple, set)):
        raw = ",".join(str(x) for x in ports_spec)
    else:
        raw = str(ports_spec).strip()
    if not raw or raw.lower() in {"all", "*", "1-65535"}:
        return None
    normalized = []
    for token in re.split(r"[\s,，;；]+", raw):
        if not token:
            continue
        if re.fullmatch(r"\d{1,5}", token):
            port = int(token)
            if not 1 <= port <= 65535:
                raise ValueError(f"端口超出有效范围 (1-65535)：{token}")
            normalized.append(str(port))
        elif re.fullmatch(r"\d{1,5}-\d{1,5}", token):
            start_s, end_s = token.split("-", 1)
            start, end = int(start_s), int(end_s)
            if not (1 <= start <= end <= 65535):
                raise ValueError(f"端口段无效：{token}")
            normalized.append(f"{start}-{end}")
        else:
            raise ValueError(f"无效端口格式：{token}")
    if not normalized:
        raise ValueError("请填写至少一个有效端口（如 22, 80, 443）或选择全部放行")
    unique = list(dict.fromkeys(normalized))
    if len(unique) > 25:
        raise ValueError("最多可填写 25 个端口或端口段")
    return unique


def resolve_nsg_ports(mode, raw, *, windows=None):
    if mode == "all":
        return None
    if mode == "common":
        if windows is None:
            return "22,80,443,3389"
        return "3389,80,443" if windows else "22,80,443"
    if mode != "custom":
        raise ValueError("请选择有效的安全组模式")
    ports = parse_nsg_ports(raw)
    if not ports:
        raise ValueError("请填写指定端口，全部开放须显式选择全部放行")
    return ",".join(ports)


def build_nsg_security_rules(nsg_ports=None):
    """Build Azure NSG rules: None means allow-all inbound & outbound; list opens specified inbound ports."""
    parsed = parse_nsg_ports(nsg_ports)
    outbound = {
        "name": "allow-all-outbound",
        "protocol": "*",
        "source_port_range": "*",
        "destination_port_range": "*",
        "source_address_prefix": "*",
        "destination_address_prefix": "*",
        "access": "Allow",
        "priority": 4000,
        "direction": "Outbound",
    }
    if not parsed:
        return [
            {
                "name": "allow-all-inbound",
                "protocol": "*",
                "source_port_range": "*",
                "destination_port_range": "*",
                "source_address_prefix": "*",
                "destination_address_prefix": "*",
                "access": "Allow",
                "priority": 100,
                "direction": "Inbound",
            },
            outbound,
        ]
    rules = []
    for idx, port_spec in enumerate(parsed):
        rules.append({
            "name": f"allow-port-{port_spec.replace('-', '_')}"[:60],
            "protocol": "*",
            "source_port_range": "*",
            "destination_port_range": port_spec,
            "source_address_prefix": "*",
            "destination_address_prefix": "*",
            "access": "Allow",
            "priority": 100 + idx * 10,
            "direction": "Inbound",
        })
    rules.append(outbound)
    return rules


MANAGED_NSG_TAG_KEY = "azmgr-rules"
RESERVED_TAG_PREFIXES = ("microsoft", "azure", "windows")


class PreVmCreationError(RuntimeError):
    """Raised when network/NSG setup receives a deterministic 4xx rejection before VM creation."""


def managed_nsg(location, ports):
    rules = [r for r in build_nsg_security_rules(ports) if r["direction"] == "Inbound"]
    for rule in rules:
        rule["name"] = "azmgr-" + rule["name"]
    return {"location": location, "tags": {MANAGED_NSG_TAG_KEY: "v1"}, "security_rules": rules}


def _extract_sku_zones(sku, location):
    loc_zones = set()
    for linfo in (getattr(sku, "location_info", None) or []):
        linfo_loc = str(getattr(linfo, "location", "") or "").lower()
        if not linfo_loc or linfo_loc == str(location or "").lower():
            for z in (getattr(linfo, "zones", None) or []):
                if isinstance(z, str) and z.strip():
                    loc_zones.add(z.strip())

    restrictions = getattr(sku, "restrictions", None) or []
    reason_codes = []
    restricted_zones = set()
    for r in restrictions:
        r_type = str(enum_value(getattr(r, "type", None)) or "")
        r_reason = str(enum_value(getattr(r, "reason_code", None)) or "")
        r_info = getattr(r, "restriction_info", None)
        r_locs = [str(loc).lower() for loc in (getattr(r_info, "locations", None) or [])]
        applies_here = (not r_locs) or (str(location or "").lower() in r_locs)
        if not applies_here:
            continue
        if r_type.lower() == "zone":
            for z in (getattr(r_info, "zones", None) or []):
                if isinstance(z, str) and z.strip():
                    restricted_zones.add(z.strip())
            if not getattr(r_info, "zones", None):
                reason_codes.append(r_reason or "ZoneRestricted")
        else:
            reason_codes.append(r_reason or r_type or "Restricted")

    if loc_zones and loc_zones.issubset(restricted_zones):
        reason_codes.append("该区域全部可用区受限")
    available_zones = sorted(loc_zones - restricted_zones)
    return available_zones, loc_zones, restricted_zones, reason_codes


def _sku_available_zones(compute, location, size):
    try:
        for sku in compute.resource_skus.list(filter=f"location eq '{location}'"):
            if getattr(sku, "resource_type", "") == "virtualMachines" and getattr(sku, "name", None) == size:
                avail_zones, _, _, _ = _extract_sku_zones(sku, location)
                return avail_zones
    except Exception:
        pass
    return []


def _create_vm_network(network, group, location, with_public_ip, with_ipv6, nsg_ports,
                       allocated_ips=None, public_ip_zones=None, network_flags=None):
    vnet = "vnet-" + group
    prefixes = ["10.0.0.0/16"]
    subnet = {"address_prefix": "10.0.0.0/24"}
    if with_ipv6:
        prefixes.append("fd00:10:0::/48")
        subnet = {"address_prefixes": ["10.0.0.0/24", "fd00:10:0:1::/64"]}
    network.virtual_networks.begin_create_or_update(group, vnet, {
        "location": location, "address_space": {"address_prefixes": prefixes}
    }).result()
    subnet_id = network.subnets.begin_create_or_update(group, vnet, "subnet-" + group, subnet).result().id
    # Create NSG before allocating billable Public IPs so validation failures never strand an IPv4.
    nsg = network.network_security_groups.begin_create_or_update(
        group, "nsg-" + group, managed_nsg(location, nsg_ports)).result()
    _emit_deploy_progress("vnet_ready", f"已创建 VNet 子网与安全组 (nsg-{group})")

    def ip_config(version, public):
        suffix = ("v6-" if version == "IPv6" else "") + group
        config = {"name": "ipconfig-" + suffix, "subnet": {"id": subnet_id}}
        if with_ipv6:
            config.update(primary=version == "IPv4", private_ip_address_version=version)
        if public:
            pip_name = ("ipv6-" if version == "IPv6" else "ip-") + group
            pip_params = {
                "location": location,
                "sku": {"name": "Standard"},
                "public_ip_allocation_method": "Static",
                "public_ip_address_version": version,
            }
            if public_ip_zones:
                pip_params["zones"] = list(public_ip_zones)
            try:
                address = network.public_ip_addresses.begin_create_or_update(group, pip_name, pip_params).result()
            except HttpResponseError as pip_err:
                if public_ip_zones and "zone" in str(pip_err).lower():
                    pip_params.pop("zones", None)
                    if network_flags is not None:
                        network_flags["zonal_ip_ok"] = False
                    address = network.public_ip_addresses.begin_create_or_update(group, pip_name, pip_params).result()
                else:
                    raise
            config["public_ip_address"] = {"id": address.id}
            ip_val = getattr(address, "ip_address", None)
            if allocated_ips is not None and isinstance(ip_val, str) and ip_val.strip():
                allocated_ips["ipv6" if version == "IPv6" else "ipv4"] = ip_val.strip()
                ip_summary = " / ".join(v for v in (allocated_ips.get("ipv4"), allocated_ips.get("ipv6")) if v)
                _emit_deploy_progress(
                    "ip_allocated",
                    f"已向 Azure 锁定公网 IP：{ip_summary}",
                    **allocated_ips,
                )
        return config

    configs = [ip_config("IPv4", with_public_ip)]
    if with_ipv6:
        configs.append(ip_config("IPv6", True))
    nic = network.network_interfaces.begin_create_or_update(group, "nicname-" + group, {
        "location": location, "ip_configurations": configs, "network_security_group": {"id": nsg.id}
    }).result()
    _emit_deploy_progress("nic_ready", "弹性网卡已完成网络与安全组绑定", **(allocated_ips or {}))
    return nic


_NON_PROVISIONED_VM_REASONS = (
    "allocationfailed",
    "zonalallocationfailed",
    "skunotavailable",
    "quotaexceeded",
    "operationnotallowed",
    "overconstrainedallocationrequest",
    "requestdisallowedbypolicy",
    "requestdisallowedbyazure",
    "disallowedbypolicy",
    "invalidtagname",
    "invalidparameter",
    "authorizationfailed",
)


def _is_non_provisioned_azure_rejection(err):
    if not isinstance(err, AzureError):
        return False
    code = getattr(err, "status_code", None)
    if isinstance(code, int) and 400 <= code < 500:
        return True
    err_obj = getattr(err, "error", None)
    err_code = str(getattr(err_obj, "code", "") or "")
    combined = (err_code + " " + str(err)).lower()
    return any(tok in combined for tok in _NON_PROVISIONED_VM_REASONS)


def create_or_update_vm(subscription_id, credential, tag, location, username, password, size, os, custom, disk,
                        with_public_ip=True, disk_type="Premium_LRS", use_spot=False, with_ipv6=False, nsg_ports=None):
    compute = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    network = NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        disk_options = {"create_option": "FromImage", "disk_size_gb": int(disk), "delete_option": "Delete"}
        if disk_type:
            disk_options["managed_disk"] = {"storage_account_type": disk_type}
        params = {
            "location": location,
            "storage_profile": {"os_disk": disk_options, "image_reference": image_reference(os)},
            "hardware_profile": {"vm_size": size},
            "os_profile": {"computer_name": tag, "admin_username": username, "admin_password": password},
            "diagnostics_profile": {"boot_diagnostics": {"enabled": False}},
        }
        if custom:
            params["os_profile"]["custom_data"] = custom
        if use_spot:
            params.update(priority="Spot", eviction_policy="Deallocate", billing_profile={"max_price": -1})
        avail_zones = _sku_available_zones(compute, location, size)
        allocated_ips = {}
        network_flags = {"zonal_ip_ok": bool(avail_zones)}
        try:
            nic = _create_vm_network(
                network, tag, location, with_public_ip, with_ipv6, nsg_ports,
                allocated_ips=allocated_ips,
                public_ip_zones=avail_zones or None,
                network_flags=network_flags,
            )
        except HttpResponseError as net_error:
            code = getattr(net_error, "status_code", None)
            if isinstance(code, int) and 400 <= code < 500:
                raise PreVmCreationError(f"建网预检被 Azure 拒绝（未启动 VM）：{net_error}") from net_error
            raise RuntimeError(f"创建未完成，已保留资源组 {tag}，请核对磁盘及公网 IP 费用。{net_error}") from net_error
        params["network_profile"] = {"network_interfaces": [{"id": nic.id, "delete_option": "Delete"}]}
        if avail_zones and network_flags.get("zonal_ip_ok"):
            zone_candidates = [[z] for z in avail_zones] + [None]
        else:
            zone_candidates = [None]
        for idx, z_opt in enumerate(zone_candidates):
            attempt_params = dict(params)
            if z_opt:
                attempt_params["zones"] = list(z_opt)
                zone_label = f"可用区 Zone {z_opt[0]}"
            else:
                zone_label = "区域默认池" if len(zone_candidates) > 1 else "默认可用池"
            _emit_deploy_progress(
                "vm_provisioning",
                f"已向 Azure 下发 {size} 开机请求（{zone_label}）",
                **allocated_ips,
            )
            try:
                compute.virtual_machines.begin_create_or_update(tag, tag, attempt_params).result()
                if z_opt:
                    allocated_ips["zone"] = z_opt[0]
                break
            except AzureError as vm_error:
                err_low = str(vm_error).lower()
                is_zone_retryable = any(k in err_low for k in (
                    "allocationfailed", "zonalallocationfailed", "overconstrainedallocationrequest", "sufficient capacity"
                ))
                if is_zone_retryable and idx + 1 < len(zone_candidates):
                    _emit_deploy_progress(
                        "vm_zone_retry",
                        f"{zone_label} 暂无空余机器，自动切换下一可用区重试…",
                        **allocated_ips,
                    )
                    continue
                if _is_non_provisioned_azure_rejection(vm_error):
                    raise PreVmCreationError(f"Azure 拒绝落地（未创建 VM，将自动清理新建资源组与 IP）：{vm_error}") from vm_error
                raise
        _emit_deploy_progress("vm_ready", "Azure 机房已返回实例就绪，正在核对入账流水", **allocated_ips)
        return allocated_ips
    except PreVmCreationError:
        raise
    except Exception as error:
        # A timeout can occur after creation. A group name alone cannot establish ownership.
        raise RuntimeError(f"创建未完成，已保留资源组 {tag}，请核对磁盘及公网 IP 费用。{error}") from error
    finally:
        network.close()
        compute.close()


def start_vm(subscription_id, credential, resource_group, vm_name):
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    async_vm_start = compute_client.virtual_machines.begin_start(resource_group, vm_name)
    async_vm_start.wait()
    return f"VM {resource_group}/{vm_name} 已完成启动并恢复算力计费"


def stop_vm(subscription_id, credential, resource_group, vm_name):
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    async_vm_deallocate = compute_client.virtual_machines.begin_deallocate(resource_group, vm_name)
    async_vm_deallocate.wait()
    return f"VM {resource_group}/{vm_name} 已停止并释放计算算力（提示：系统盘与绑定的静态公网 IPv4 仍会继续计费）"


def delete_vm(subscription_id, credential, resource_group):
    if protected_group(resource_group):
        raise ValueError("面板禁止删除 Azure 网络监控资源组")
    resource_client = ResourceManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        resource_client.resource_groups.begin_delete(resource_group).result()
        exists = resource_client.resource_groups.check_existence(resource_group)
        if exists is True:
            raise RuntimeError(f"资源组 {resource_group} 删除请求已返回，但 Azure 二次核验仍存在，请稍候核对")
        verified_txt = "已通过 Azure check_existence=False 二次核验不存在" if exists is False else "已由 Azure LRO 确认删除完成"
        return f"已删除整个资源组 {resource_group}（{verified_txt}），组内 VM、网卡、公网 IP 与磁盘已停止计费"
    finally:
        resource_client.close()


def change_ip(subscription_id, credential, resource_group_name, vm_name):
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    network_client = NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())
    vm = compute_client.virtual_machines.get(resource_group_name, vm_name)

    try:
        interfaces = vm.network_profile.network_interfaces
        nic_reference = next((ref for ref in interfaces if getattr(ref, "primary", False)), interfaces[0])
        nic_resource_group, nic_name = resource_id_parts(nic_reference.id)
        nic = network_client.network_interfaces.get(nic_resource_group, nic_name)
        ip_configuration = next(
            configuration for configuration in nic.ip_configurations
            if configuration.public_ip_address and
            str(enum_value(getattr(configuration, "private_ip_address_version", None)) or "IPv4").lower() == "ipv4")
        original_public_id = ip_configuration.public_ip_address.id
        public_ip_resource_group, public_ip_name = resource_id_parts(original_public_id)
        public_ip = network_client.public_ip_addresses.get(public_ip_resource_group, public_ip_name)
    except (AttributeError, IndexError, StopIteration, ValueError):
        logger.exception("VM %s/%s has no replaceable public IP address", resource_group_name, vm_name)
        raise RuntimeError("未找到可替换的公网 IP")

    if str(enum_value(public_ip.public_ip_address_version) or "IPv4").lower() != "ipv4":
        raise RuntimeError("此操作仅支持更换公网 IPv4，已保留原有地址。")
    allocation_method = str(getattr(public_ip.public_ip_allocation_method, "value",
                                    public_ip.public_ip_allocation_method)).lower()
    if allocation_method == "dynamic":
        old_addr = getattr(public_ip, "ip_address", None) or public_ip_name
        logger.info("Changing dynamic public IP for VM %s/%s by deallocating and starting it",
                    resource_group_name, vm_name)
        compute_client.virtual_machines.begin_deallocate(resource_group_name, vm_name).wait()
        time.sleep(10)
        compute_client.virtual_machines.begin_start(resource_group_name, vm_name).wait()
        new_addr = None
        try:
            refreshed = network_client.public_ip_addresses.get(public_ip_resource_group, public_ip_name)
            new_addr = getattr(refreshed, "ip_address", None)
        except Exception:
            logger.debug("Could not fetch refreshed dynamic public IP for %s", public_ip_name)
        if new_addr:
            return f"已释放并重启 VM，动态公网 IPv4 已重新分配为 {new_addr}（原 {old_addr}）"
        return f"已释放并重启 VM，已触发动态公网 IPv4 重新分配（原 {old_addr}）"

    if allocation_method != "static":
        logger.error("VM %s/%s public IP %s uses unsupported allocation method %s",
                     resource_group_name, vm_name, public_ip_name, public_ip.public_ip_allocation_method)
        raise RuntimeError("不支持的公网 IP 分配方式")

    replacement_ip_name = "{}-{}".format(public_ip_name[:71], uuid.uuid4().hex[:8])
    replacement_parameters = {
        "location": public_ip.location,
        "sku": {"name": "Standard"},
        "public_ip_allocation_method": "Static",
        "public_ip_address_version": getattr(public_ip.public_ip_address_version, "value",
                                               public_ip.public_ip_address_version) or "IPV4"
    }
    if public_ip.zones:
        replacement_parameters["zones"] = public_ip.zones

    replacement_ip = None
    try:
        logger.info("Creating replacement static public IP %s for VM %s/%s",
                    replacement_ip_name, resource_group_name, vm_name)
        replacement_ip = network_client.public_ip_addresses.begin_create_or_update(
            public_ip_resource_group, replacement_ip_name, replacement_parameters).result()
        ip_configuration.public_ip_address = {"id": replacement_ip.id}
        network_client.network_interfaces.begin_create_or_update(
            nic_resource_group, nic_name, nic).result()
        confirmed = network_client.network_interfaces.get(nic_resource_group, nic_name)
        bound = {getattr(config.public_ip_address, "id", "").lower()
                 for config in confirmed.ip_configurations if config.public_ip_address}
        if replacement_ip.id.lower() not in bound:
            raise RuntimeError(f"未确认新 IPv4 绑定，保留旧地址。请核查 {replacement_ip_name}。")
        network_client.public_ip_addresses.begin_delete(
            public_ip_resource_group, public_ip_name).result()
        return (f"公网 IPv4 已更换为 {getattr(replacement_ip, 'ip_address', None) or replacement_ip_name}"
                f"（原 {getattr(public_ip, 'ip_address', None) or public_ip_name}）")
    except Exception:
        # Only compensate after a fresh read proves the old binding survived.
        cleaned = False
        if replacement_ip is not None:
            try:
                current = network_client.network_interfaces.get(nic_resource_group, nic_name)
                ids = {c.public_ip_address.id.lower() for c in current.ip_configurations if c.public_ip_address}
                old_id = original_public_id.lower()
                if old_id in ids and replacement_ip.id.lower() not in ids:
                    candidate = network_client.public_ip_addresses.get(public_ip_resource_group, replacement_ip_name)
                    if (candidate.id.lower() == replacement_ip.id.lower() and not candidate.ip_configuration
                            and not getattr(candidate, "nat_gateway", None)):
                        network_client.public_ip_addresses.begin_delete(public_ip_resource_group, replacement_ip_name).result()
                        cleaned = True
            except Exception:
                logger.warning("Could not verify IP cleanup for %s", replacement_ip_name)
        if cleaned:
            raise RuntimeError("换 IP 失败，已保留原地址并清理新地址") from None
        raise RuntimeError(f"换 IP 未完整完成，请核对 {public_ip_resource_group} 中 {public_ip_name} 和 {replacement_ip_name} 的绑定及费用")


def update_vm_nsg_ports(subscription_id, credential, resource_group_name, vm_name, nsg_ports=None):
    """Update (or create and attach) the VM primary NIC Network Security Group rules."""
    parsed = parse_nsg_ports(nsg_ports)
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    network_client = NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())
    vm = compute_client.virtual_machines.get(resource_group_name, vm_name)
    interfaces = getattr(getattr(vm, "network_profile", None), "network_interfaces", None) or []
    if not interfaces:
        raise RuntimeError("该 VM 未挂载网络接口")
    nic_ref = next((ref for ref in interfaces if getattr(ref, "primary", False)), interfaces[0])
    nic_rg, nic_name = resource_id_parts(nic_ref.id)
    nic = network_client.network_interfaces.get(nic_rg, nic_name)
    nsg_ref = getattr(nic, "network_security_group", None)
    if nsg_ref and getattr(nsg_ref, "id", None):
        nsg_rg, nsg_name = resource_id_parts(nsg_ref.id)
        nsg_obj = network_client.network_security_groups.get(nsg_rg, nsg_name)
        attached = getattr(nsg_obj, "network_interfaces", None) or []
        if (getattr(nsg_obj, "subnets", None) or len(attached) != 1
                or attached[0].id.lower() != nic_ref.id.lower()):
            raise RuntimeError("安全组已共享或无法确认独占，未修改。请先在 Azure 分配独立安全组。")
        # Only replace rules explicitly owned by this panel. Preserve custom rules and metadata.
        existing_tags = getattr(nsg_obj, "tags", None) or {}
        managed = (
            existing_tags.get(MANAGED_NSG_TAG_KEY) == "v1"
            or existing_tags.get("azure-manager-rules") == "v1"
        )
        existing = [r for r in (nsg_obj.security_rules or []) if not (managed and r.name.startswith("azmgr-allow-"))]
        if any(r.name == "allow-all-inbound" for r in existing) and parsed:
            raise RuntimeError("已有未托管的全部入站放行规则，请先在 Azure 核对并移除该规则。")
        used = {r.priority for r in existing if str(enum_value(r.direction)).lower() == "inbound"}
        available = iter(p for p in range(3000, 4097) if p not in used)
        new_rules = []
        for rule in build_nsg_security_rules(parsed):
            if rule["direction"] != "Inbound":
                continue
            rule["name"] = "azmgr-" + rule["name"]
            rule["priority"] = next(available, None)
            if not rule["priority"] or any(r.name.lower() == rule["name"].lower() for r in existing):
                raise RuntimeError("安全组规则重名或优先级已满，已停止修改")
            new_rules.append(rule)
        nsg_obj.security_rules = existing + new_rules
        clean_tags = {
            k: v for k, v in existing_tags.items()
            if not str(k).lower().startswith(RESERVED_TAG_PREFIXES)
        }
        nsg_obj.tags = {**clean_tags, MANAGED_NSG_TAG_KEY: "v1"}
        network_client.network_security_groups.begin_create_or_update(nsg_rg, nsg_name, nsg_obj).result()
    else:
        nsg_rg = nic_rg
        nsg_name = f"nsg-{vm_name[:60]}-{uuid.uuid4().hex[:10]}"
        nsg_result = network_client.network_security_groups.begin_create_or_update(
            nsg_rg, nsg_name, managed_nsg(nic.location or vm.location, parsed)
        ).result()
        nic.network_security_group = {"id": nsg_result.id}
        network_client.network_interfaces.begin_create_or_update(nic_rg, nic_name, nic).result()

    summary = "全部端口放行 (1-65535)" if not parsed else ", ".join(parsed)
    return f"安全组 {nsg_name} 已放行：{summary}"


def subnet_id_parts(subnet_id):
    """从 ARM 子网 ID 中提取资源组、VNet 名称与子网名称。"""
    parts = subnet_id.strip("/").split("/")
    rg_idx = next(index for index, part in enumerate(parts) if part.lower() == "resourcegroups")
    vnet_idx = next(index for index, part in enumerate(parts) if part.lower() == "virtualnetworks")
    sub_idx = next(index for index, part in enumerate(parts) if part.lower() == "subnets")
    return parts[rg_idx + 1], parts[vnet_idx + 1], parts[sub_idx + 1]


def _pick_ipv6_subnet_prefix(vnet_v6_prefix, sibling_subnets=None):
    """Pick an unused /64 prefix inside the given VNet IPv6 address space."""
    used = set()
    for sub in (sibling_subnets or []):
        for p in (getattr(sub, "address_prefixes", None) or []):
            if ":" in str(p):
                used.add(str(p).lower())
        single = getattr(sub, "address_prefix", None)
        if single and ":" in str(single):
            used.add(str(single).lower())
    base = str(vnet_v6_prefix).split("/", 1)[0].rstrip(":")
    # E.g. fd00:10:0 -> fd00:10:0:1::/64 ...
    for idx in range(1, 255):
        candidate = f"{base}:{idx}::/64"
        if candidate.lower() not in used:
            return candidate
    raise RuntimeError("该 VNet 的 IPv6 子网前缀已全部占用，无法自动分配 /64 前缀")


def manage_vm_dual_stack_ipv6(subscription_id, credential, resource_group_name, vm_name, mode="enable_ipv6"):
    """Add Microsoft Learn dual-stack IPv6 to an existing VM NIC, or detach & delete paid IPv4."""
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    network_client = NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        vm = compute_client.virtual_machines.get(resource_group_name, vm_name)
        interfaces = getattr(getattr(vm, "network_profile", None), "network_interfaces", None) or []
        if not interfaces:
            raise RuntimeError("该 VM 未挂载网络接口")
        nic_ref = next((ref for ref in interfaces if getattr(ref, "primary", False)), interfaces[0])
        nic_rg, nic_name = resource_id_parts(nic_ref.id)
        nic = network_client.network_interfaces.get(nic_rg, nic_name)
        configs = list(getattr(nic, "ip_configurations", None) or [])
        if not configs:
            raise RuntimeError("该 VM 网卡缺少 IP 配置")

        ipv4_cfg = next(
            (c for c in configs if str(enum_value(getattr(c, "private_ip_address_version", None)) or "IPv4").lower() == "ipv4"),
            None,
        )
        if ipv4_cfg is None:
            raise RuntimeError("未找到主 IPv4 配置，微软要求网卡保留至少一个主 IPv4 配置")

        if mode == "drop_ipv4":
            pub_ref = getattr(ipv4_cfg, "public_ip_address", None)
            old_id = getattr(pub_ref, "id", None) if pub_ref else None
            if not old_id:
                return "当前 VM 未绑定公网 IPv4，无需释放"
            old_rg, old_name = resource_id_parts(old_id)
            old_pip = network_client.public_ip_addresses.get(old_rg, old_name)
            old_ip_str = getattr(old_pip, "ip_address", None) or old_name
            ipv4_cfg.public_ip_address = None
            network_client.network_interfaces.begin_create_or_update(nic_rg, nic_name, nic).result()
            confirmed = network_client.network_interfaces.get(nic_rg, nic_name)
            still_bound = any(
                getattr(getattr(c, "public_ip_address", None), "id", "").lower() == old_id.lower()
                for c in (getattr(confirmed, "ip_configurations", None) or [])
            )
            if still_bound:
                raise RuntimeError(f"未能确认解绑 {old_name}，已保留原状态，请核对费用")
            network_client.public_ip_addresses.begin_delete(old_rg, old_name).result()
            return f"已卸载并删除公网 IPv4（{old_ip_str}），预计每月省 $3.65；已保留私网 IPv4"

        if mode == "upgrade_v4_standard":
            pub_ref = getattr(ipv4_cfg, "public_ip_address", None)
            old_id = getattr(pub_ref, "id", None) if pub_ref else None
            if not old_id:
                raise RuntimeError("当前 VM 未绑定公网 IPv4，无需升级")
            old_rg, old_name = resource_id_parts(old_id)
            old_pip = network_client.public_ip_addresses.get(old_rg, old_name)
            old_sku = str(enum_value(getattr(getattr(old_pip, "sku", None), "name", None)) or "").lower()
            if old_sku == "standard":
                return "该 VM 的公网 IPv4 已是 Standard SKU，无需升级"

            # Standard SKU public IPs drop all inbound traffic without an NSG; guard before migrating
            has_nsg = bool(getattr(getattr(nic, "network_security_group", None), "id", None))
            if not has_nsg:
                subnet_ref = getattr(ipv4_cfg, "subnet", None)
                if subnet_ref and getattr(subnet_ref, "id", None):
                    vnet_rg, vnet_name, subnet_name = subnet_id_parts(subnet_ref.id)
                    subnet_obj = network_client.subnets.get(vnet_rg, vnet_name, subnet_name)
                    has_nsg = bool(getattr(getattr(subnet_obj, "network_security_group", None), "id", None))
            if not has_nsg:
                raise RuntimeError(
                    "检测到当前网卡与子网均未绑定安全组（NSG）；迁移为 Standard SKU 后微软将默认拦截所有入站连接。"
                    "请先点击该实例的「安全组」按钮放行端口（如 22），再执行迁移"
                )

            old_ip_str = getattr(old_pip, "ip_address", None) or old_name
            new_pip_name = f"{old_name[:71]}-std-{uuid.uuid4().hex[:6]}"
            new_pip_params = {
                "location": getattr(old_pip, "location", None) or nic.location,
                "sku": {"name": "Standard"},
                "public_ip_allocation_method": "Static",
                "public_ip_address_version": "IPv4",
            }
            new_pip = None
            try:
                new_pip = network_client.public_ip_addresses.begin_create_or_update(
                    old_rg, new_pip_name, new_pip_params
                ).result()
                ipv4_cfg.public_ip_address = {"id": new_pip.id}
                network_client.network_interfaces.begin_create_or_update(nic_rg, nic_name, nic).result()
                confirmed = network_client.network_interfaces.get(nic_rg, nic_name)
                bound = {
                    getattr(getattr(c, "public_ip_address", None), "id", "").lower()
                    for c in (getattr(confirmed, "ip_configurations", None) or [])
                    if getattr(c, "public_ip_address", None)
                }
                if new_pip.id.lower() not in bound:
                    raise RuntimeError(f"未能确认新 Standard IPv4 绑定，已保留旧地址，请核查 {new_pip_name}")
                network_client.public_ip_addresses.begin_delete(old_rg, old_name).result()
                new_addr = getattr(new_pip, "ip_address", None) or new_pip_name
                return f"已将退役 Basic IPv4（{old_ip_str}）迁移为 Standard 静态 IPv4：{new_addr}，现在可继续追加免费双栈 IPv6"
            except Exception:
                if new_pip is not None:
                    try:
                        cur = network_client.network_interfaces.get(nic_rg, nic_name)
                        ids = {
                            getattr(getattr(c, "public_ip_address", None), "id", "").lower()
                            for c in (getattr(cur, "ip_configurations", None) or [])
                            if getattr(c, "public_ip_address", None)
                        }
                        if old_id.lower() in ids and new_pip.id.lower() not in ids:
                            cand = network_client.public_ip_addresses.get(old_rg, new_pip_name)
                            if cand.id.lower() == new_pip.id.lower() and not getattr(cand, "ip_configuration", None):
                                network_client.public_ip_addresses.begin_delete(old_rg, new_pip_name).result()
                    except Exception:
                        logger.warning("Could not clean up new Standard IP %s after rollback", new_pip_name)
                raise

        if mode != "enable_ipv6":
            raise RuntimeError("不支持的 IPv6 操作模式")

        ipv6_cfg = next(
            (c for c in configs if str(enum_value(getattr(c, "private_ip_address_version", None)) or "").lower() == "ipv6"),
            None,
        )
        if ipv6_cfg and getattr(getattr(ipv6_cfg, "public_ip_address", None), "id", None):
            return "该 VM 已绑定公网 IPv6，无需重复配置"

        # Azure forbids mixing Basic IPv4 Public IP with Standard IPv6 Public IP on one NIC
        existing_v4_pub_id = getattr(getattr(ipv4_cfg, "public_ip_address", None), "id", None)
        if existing_v4_pub_id:
            v4_rg, v4_name = resource_id_parts(existing_v4_pub_id)
            v4_pip = network_client.public_ip_addresses.get(v4_rg, v4_name)
            v4_sku = str(enum_value(getattr(getattr(v4_pip, "sku", None), "name", None)) or "").lower()
            if v4_sku == "basic":
                raise RuntimeError(
                    "原网卡绑定的是已退役 Basic SKU IPv4，微软禁止与 Standard 公网 IPv6 混用；"
                    "请在当前弹窗先选「迁移为 Standard 静态 IPv4」或「卸载并删除公网 IPv4」"
                )

        subnet_ref = getattr(ipv4_cfg, "subnet", None)
        if not subnet_ref or not getattr(subnet_ref, "id", None):
            raise RuntimeError("网卡未关联虚拟网络子网，无法开启双栈 IPv6")
        vnet_rg, vnet_name, subnet_name = subnet_id_parts(subnet_ref.id)

        # Step 1: Ensure VNet includes IPv6 address space
        vnet = network_client.virtual_networks.get(vnet_rg, vnet_name)
        vnet_prefixes = list(getattr(getattr(vnet, "address_space", None), "address_prefixes", None) or [])
        v6_vnet_prefix = next((str(p) for p in vnet_prefixes if ":" in str(p)), None)
        if not v6_vnet_prefix:
            v6_vnet_prefix = "fd00:10:0::/48"
            vnet.address_space.address_prefixes = [*vnet_prefixes, v6_vnet_prefix]
            vnet = network_client.virtual_networks.begin_create_or_update(vnet_rg, vnet_name, vnet).result()

        # Step 2: Ensure target Subnet includes a /64 IPv6 prefix
        subnet = network_client.subnets.get(vnet_rg, vnet_name, subnet_name)
        sub_prefixes = list(
            getattr(subnet, "address_prefixes", None)
            or ([subnet.address_prefix] if getattr(subnet, "address_prefix", None) else [])
        )
        if not any(":" in str(p) for p in sub_prefixes):
            v6_sub_prefix = _pick_ipv6_subnet_prefix(v6_vnet_prefix, getattr(vnet, "subnets", None))
            subnet.address_prefixes = [*sub_prefixes, v6_sub_prefix]
            subnet.address_prefix = None
            subnet = network_client.subnets.begin_create_or_update(vnet_rg, vnet_name, subnet_name, subnet).result()

        # Step 3: Create Standard Static Public IPv6
        v6_pip_name = f"ipv6-{vm_name[:52]}-{uuid.uuid4().hex[:6]}"
        v6_pip_params = {
            "location": nic.location,
            "sku": {"name": "Standard"},
            "public_ip_allocation_method": "Static",
            "public_ip_address_version": "IPv6",
        }
        v6_pip = network_client.public_ip_addresses.begin_create_or_update(
            nic_rg, v6_pip_name, v6_pip_params
        ).result()

        # Step 4: Bind IPv6 configuration onto NIC (keeping primary=True on IPv4)
        try:
            ipv4_cfg.primary = True
            if ipv6_cfg is not None:
                ipv6_cfg.primary = False
                ipv6_cfg.public_ip_address = {"id": v6_pip.id}
                ipv6_cfg.subnet = {"id": subnet.id}
            else:
                configs.append({
                    "name": f"ipconfig-v6-{vm_name[:44]}",
                    "primary": False,
                    "private_ip_address_version": "IPv6",
                    "private_ip_allocation_method": "Dynamic",
                    "subnet": {"id": subnet.id},
                    "public_ip_address": {"id": v6_pip.id},
                })
                nic.ip_configurations = configs
            network_client.network_interfaces.begin_create_or_update(nic_rg, nic_name, nic).result()
        except Exception:
            try:
                candidate = network_client.public_ip_addresses.get(nic_rg, v6_pip_name)
                if not getattr(candidate, "ip_configuration", None):
                    network_client.public_ip_addresses.begin_delete(nic_rg, v6_pip_name).result()
            except Exception:
                logger.warning("Could not clean up orphan IPv6 %s after NIC update failure", v6_pip_name)
            raise

        v6_addr = getattr(v6_pip, "ip_address", None) or v6_pip_name
        return (
            f"已配置双栈公网 IPv6：{v6_addr}（免费 $0/月；原有安全组 * 规则同时生效）。"
            f"若旧机/DD系统内 ip -6 addr 未见全球地址，请在系统启用 DHCPv6 并配好 IPv6 DNS，实测 {v6_addr} 可连后再卸载 IPv4"
        )
    finally:
        network_client.close()
        compute_client.close()


def resource_id_parts(resource_id):
    """从 ARM 资源 ID 中提取资源组和资源名称。"""
    parts = resource_id.strip("/").split("/")
    resource_groups_index = next(index for index, part in enumerate(parts) if part.lower() == "resourcegroups")
    return parts[resource_groups_index + 1], parts[-1]


def enum_value(value):
    return getattr(value, "value", value) if value is not None else None


def vm_power_state(compute_client, resource_group, vm_name, instance_view=None):
    if not getattr(instance_view, "statuses", None):
        instance_view = compute_client.virtual_machines.instance_view(resource_group, vm_name)
    for status in getattr(instance_view, "statuses", []) or []:
        code = getattr(status, "code", "") or ""
        if code.lower().startswith("powerstate/"):
            state = code.split("/", 1)[1].lower()
            return {
                "running": "运行中",
                "starting": "启动中",
                "stopping": "停止中",
                "stopped": "已停止",
                "deallocating": "释放中",
                "deallocated": "已停止并释放",
            }.get(state, getattr(status, "display_status", None) or state)
    return "未知"


def _network_index(operations):
    try:
        return {item.id.lower(): item for item in operations.list_all()}
    except pacing.CloudBusy:
        raise
    except Exception:
        logger.warning("Network inventory unavailable, using per-resource reads")
        return {}


def vm_network_addresses(network_client, vm, nics=None, ips=None):
    private_ips = []
    public_ips = []
    network_profile = getattr(vm, "network_profile", None)
    for nic_reference in getattr(network_profile, "network_interfaces", []) or []:
        nic_resource_group, nic_name = resource_id_parts(nic_reference.id)
        nic = (nics or {}).get(nic_reference.id.lower()) or network_client.network_interfaces.get(nic_resource_group, nic_name)
        for ip_configuration in getattr(nic, "ip_configurations", []) or []:
            private_ip = getattr(ip_configuration, "private_ip_address", None)
            if private_ip:
                private_ips.append(private_ip)
            public_ip_reference = getattr(ip_configuration, "public_ip_address", None)
            if not public_ip_reference or not getattr(public_ip_reference, "id", None):
                continue
            public_ip_resource_group, public_ip_name = resource_id_parts(public_ip_reference.id)
            public_ip = (ips or {}).get(public_ip_reference.id.lower()) or network_client.public_ip_addresses.get(public_ip_resource_group, public_ip_name)
            public_ip_address = getattr(public_ip, "ip_address", None)
            if public_ip_address:
                public_ips.append(public_ip_address)
    return private_ips, public_ips


def list_vms(subscription_id, credential):
    network_client = NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        return _list_vm_details(compute_client, network_client)
    finally:
        for client in (network_client, compute_client):
            if hasattr(client, "close"):
                client.close()


def _list_vm_details(compute_client, network_client):
    virtual_machines = []
    # Fetch full VM models first; Azure omits hardware/storage/network profiles when status_only='true'.
    vms = list(compute_client.virtual_machines.list_all())
    status_views = {}
    if vms and any(not getattr(getattr(v, "instance_view", None), "statuses", None) for v in vms):
        try:
            for sv in compute_client.virtual_machines.list_all(status_only="true"):
                sid = getattr(sv, "id", None)
                iv = getattr(sv, "instance_view", None)
                if sid and getattr(iv, "statuses", None):
                    status_views[sid.lower()] = iv
        except pacing.CloudBusy:
            raise
        except Exception:
            pass
    nics = ips = {}
    if len(vms) > 1:
        nics = _network_index(network_client.network_interfaces)
        if any(getattr(cfg, "public_ip_address", None) for nic in nics.values()
               for cfg in (nic.ip_configurations or [])):
            ips = _network_index(network_client.public_ip_addresses)
    for vm in vms:
        resource_group, _ = resource_id_parts(vm.id)
        details_error = None
        try:
            private_ips, public_ips = vm_network_addresses(network_client, vm, nics, ips)
        except pacing.CloudBusy:
            raise
        except Exception:
            logger.exception("Failed to load IP addresses for VM %s/%s", resource_group, vm.name)
            private_ips, public_ips = [], []
            details_error = "部分详情读取失败"
        try:
            inst_view = getattr(vm, "instance_view", None) or status_views.get((getattr(vm, "id", "") or "").lower())
            power_state = vm_power_state(compute_client, resource_group, vm.name, inst_view)
        except pacing.CloudBusy:
            raise
        except Exception:
            logger.exception("Failed to load power state for VM %s/%s", resource_group, vm.name)
            power_state = "读取失败"
            details_error = "部分详情读取失败"

        hardware_profile = getattr(vm, "hardware_profile", None)
        storage_profile = getattr(vm, "storage_profile", None)
        os_disk = getattr(storage_profile, "os_disk", None)
        virtual_machines.append({
            "name": vm.name,
            "resource_group": resource_group,
            "location": getattr(vm, "location", None) or "-",
            "size": enum_value(getattr(hardware_profile, "vm_size", None)) or "-",
            "use_spot": str(enum_value(getattr(vm, "priority", None))).lower() == "spot",
            "os_type": enum_value(getattr(os_disk, "os_type", None)) or "-",
            "os_disk": {"name": getattr(os_disk, "name", None),
                        "size": getattr(os_disk, "disk_size_gb", None),
                        "sku": enum_value(getattr(getattr(os_disk, "managed_disk", None), "storage_account_type", None))},
            "power_state": power_state,
            "private_ips": private_ips,
            "public_ips": public_ips,
            "details_error": details_error,
        })
    return sorted(virtual_machines, key=lambda item: (item["resource_group"].lower(), item["name"].lower()))


def get_region_availability(subscription_id, credential, location):
    """Query region VM SKU restrictions (location & zone) AND real vCPU/family quota availability."""
    compute_client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    skus = {}
    quotas = []
    usage_by_name = {}
    try:
        for usage in compute_client.usage.list(location):
            name_obj = getattr(usage, "name", None)
            u_name = getattr(name_obj, "value", "") or ""
            u_local = getattr(name_obj, "localized_value", "") or u_name
            current = int(getattr(usage, "current_value", 0) or 0)
            limit = int(getattr(usage, "limit", 0) or 0)
            remaining = max(0, limit - current)
            entry = {
                "name": u_name,
                "label": u_local,
                "current": current,
                "limit": limit,
                "remaining": remaining,
            }
            if u_name:
                usage_by_name[u_name.lower()] = entry
            if u_name in {"cores", "virtualMachines"} or (
                limit > 0 and (current > 0 or "standardb" in u_name.lower() or "standardd" in u_name.lower())
            ):
                quotas.append(entry)

        cores_entry = usage_by_name.get("cores")
        vms_entry = usage_by_name.get("virtualmachines")

        for sku in compute_client.resource_skus.list(filter=f"location eq '{location}'"):
            if getattr(sku, "resource_type", "") != "virtualMachines":
                continue
            name = getattr(sku, "name", None)
            if not name:
                continue
            caps = {
                getattr(c, "name", ""): getattr(c, "value", "")
                for c in (getattr(sku, "capabilities", None) or [])
            }
            arch_raw = (caps.get("CpuArchitectureType") or "x64").lower()
            arch = "arm64" if "arm" in arch_raw else "x64"
            try:
                vcpus = int(float(caps.get("vCPUs") or 0))
            except (TypeError, ValueError):
                vcpus = 0
            try:
                memory_gb = float(caps.get("MemoryGB") or 0)
            except (TypeError, ValueError):
                memory_gb = 0.0

            avail_zones, _loc_zones, _restricted_zones, reason_codes = _extract_sku_zones(sku, location)

            family_name = getattr(sku, "family", "") or ""
            family_entry = usage_by_name.get(family_name.lower()) if family_name else None

            # Cross-check real quota availability so exhausted or 0-limit families are NEVER shown as deployable
            if vms_entry is not None and vms_entry["remaining"] < 1:
                reason_codes.append(f"VM数量配额已满({vms_entry['current']}/{vms_entry['limit']})")
            elif cores_entry is not None and cores_entry["remaining"] < max(1, vcpus):
                reason_codes.append(f"区域总vCPU不足(剩{cores_entry['remaining']}/{cores_entry['limit']})")
            elif family_entry is not None and family_entry["remaining"] < max(1, vcpus):
                reason_codes.append(f"系列配额不足(剩{family_entry['remaining']}/{family_entry['limit']})")

            available = len(reason_codes) == 0
            reason_text = "可用" if available else "、".join(
                RESTRICTION_REASON_LABELS.get(code, code) for code in dict.fromkeys(reason_codes)
            )
            skus[name] = {
                "name": name,
                "family": family_name,
                "family_remaining": family_entry["remaining"] if family_entry is not None else None,
                "vcpus": vcpus,
                "memory_gb": memory_gb,
                "arch": arch,
                "zones": avail_zones,
                "available": available,
                "reason": reason_text,
            }
    finally:
        compute_client.close()

    return {"location": location, "skus": skus, "quotas": quotas}
