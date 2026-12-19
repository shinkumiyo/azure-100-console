"""Read-only subscription inventory and safe cleanup of unattached billable resources."""
import pacing
from azure.core.exceptions import ResourceNotFoundError, ServiceRequestError, ServiceResponseError
from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout as RequestsTimeout
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.network import NetworkManagementClient
from azure.mgmt.resource import ResourceManagementClient

import function


def _rg_from_id(resource_id):
    if not resource_id:
        return ""
    try:
        rg, _ = function.resource_id_parts(resource_id)
        return rg
    except Exception:
        return ""


def inventory(subscription_id, credential):
    result = {"disks": [], "ips": [], "resource_groups": [], "errors": []}
    clients = [
        ("disks", ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())),
        ("ips", NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())),
        ("resource_groups", ResourceManagementClient(credential, subscription_id, **pacing.sdk_options())),
    ]
    last_error = None
    try:
        for category, client in clients:
            try:
                if category == "disks":
                    for disk in client.disks.list():
                        result["disks"].append({
                            "name": disk.name,
                            "resource_group": _rg_from_id(getattr(disk, "id", None)),
                            "location": disk.location,
                            "size": disk.disk_size_gb,
                            "sku": getattr(getattr(disk, "sku", None), "name", "") or "",
                            "attached": bool(disk.managed_by or getattr(disk, "managed_by_extended", None)),
                        })
                elif category == "ips":
                    for ip in client.public_ip_addresses.list_all():
                        addr = ip.ip_address or "待分配"
                        ver = function.enum_value(getattr(ip, "public_ip_address_version", None)) or (
                            "IPv6" if ":" in addr else "IPv4"
                        )
                        result["ips"].append({
                            "name": ip.name,
                            "resource_group": _rg_from_id(getattr(ip, "id", None)),
                            "location": ip.location,
                            "address": addr,
                            "version": ver,
                            "sku": function.enum_value(getattr(ip.sku, "name", None)) or "",
                            "allocation": function.enum_value(getattr(ip, "public_ip_allocation_method", None)) or "",
                            "attached": bool(ip.ip_configuration or getattr(ip, "nat_gateway", None)),
                        })
                else:
                    for rg in client.resource_groups.list():
                        rg_name = getattr(rg, "name", "") or ""
                        if not rg_name:
                            continue
                        props = getattr(rg, "properties", None)
                        result["resource_groups"].append({
                            "name": rg_name,
                            "location": getattr(rg, "location", "") or "",
                            "state": getattr(props, "provisioning_state", "") or "",
                        })
            except (pacing.CloudBusy, ServiceRequestError, ServiceResponseError,
                    RequestsConnectionError, RequestsTimeout):
                raise
            except Exception as error:
                status = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
                if status in (401, 429):
                    raise
                last_error = error
                result["errors"].append(category)
        core_errors = [e for e in result["errors"] if e in ("disks", "ips")]
        if len(core_errors) == 2 and last_error is not None:
            raise last_error
    finally:
        for _, client in clients:
            client.close()
    return result


def delete_unattached_disk(subscription_id, credential, resource_group, disk_name):
    client = ComputeManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        disk = client.disks.get(resource_group, disk_name)
        if disk.managed_by or getattr(disk, "managed_by_extended", None):
            raise RuntimeError("该磁盘仍挂载在 VM 上，请先解绑或删除 VM / 整组")
        client.disks.begin_delete(resource_group, disk_name).result()
        verified = False
        try:
            still = client.disks.get(resource_group, disk_name)
            if isinstance(getattr(still, "id", None), str) and still.id:
                raise RuntimeError(f"磁盘 {resource_group}/{disk_name} 删除请求已返回，但 Azure 二次核验仍存在")
        except ResourceNotFoundError:
            verified = True
        except RuntimeError:
            raise
        except Exception:
            verified = False
        badge = "（已通过 Azure 二次核验不存在）" if verified else "（已提交 Azure 完成删除）"
        return f"已删除未挂载磁盘 {resource_group}/{disk_name}{badge}"
    finally:
        client.close()


def delete_unattached_ip(subscription_id, credential, resource_group, ip_name):
    client = NetworkManagementClient(credential, subscription_id, **pacing.sdk_options())
    try:
        ip = client.public_ip_addresses.get(resource_group, ip_name)
        if ip.ip_configuration or getattr(ip, "nat_gateway", None):
            raise RuntimeError("该公网 IP 仍关联着网卡或网关，请先卸载绑定或使用「卸载删 IP」")
        client.public_ip_addresses.begin_delete(resource_group, ip_name).result()
        verified = False
        try:
            still = client.public_ip_addresses.get(resource_group, ip_name)
            if isinstance(getattr(still, "id", None), str) and still.id:
                raise RuntimeError(f"公网 IP {resource_group}/{ip_name} 删除请求已返回，但 Azure 二次核验仍存在")
        except ResourceNotFoundError:
            verified = True
        except RuntimeError:
            raise
        except Exception:
            verified = False
        badge = "（已通过 Azure 二次核验不存在）" if verified else "（已提交 Azure 完成删除）"
        return f"已删除未关联公网 IP {resource_group}/{ip_name}{badge}"
    finally:
        client.close()
