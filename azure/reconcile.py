"""One read-only check per interrupted operation. A check never replays a write."""
from collections import Counter
from datetime import datetime
import re

KINDS = {
    "microsoft.compute/virtualmachines": "VM",
    "microsoft.network/publicipaddresses": "公网 IP",
    "microsoft.compute/disks": "磁盘",
    "microsoft.network/networkinterfaces": "网卡",
}


def inspect_group(panel, record, group):
    if not re.fullmatch(r"[\w.()-]{1,90}", group) or panel._arm_cooldown_remaining(record.id):
        return "当前无法自动核对。请稍后同步实例和附属资源。"
    credential = client = None
    try:
        credential = panel.azure_credential(record)
        client = panel.function.ResourceManagementClient(credential, record.subscription_id, **panel.pacing.sdk_options())
        found = Counter()
        for resource in client.resources.list_by_resource_group(group):
            label = KINDS.get(str(resource.type).lower())
            if label:
                found[label] += 1
        if found:
            return ("核对资源组 " + group + "：" + "、".join(f"{k} × {v}" for k, v in found.items())
                    + "。请先核实归属和费用，勿重复开机。")
        return "本次查询未发现 VM、网卡、公网 IP 或磁盘。云端状态可能仍在变化。"
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return "当前未找到该资源组，重试前请在门户核对。"
        panel._record_arm_rate_limit_if_429(record.id, exc)
        return "无法核对，资源可能继续计费。请同步实例或在门户查看资源组。"
    finally:
        for obj in (client, credential):
            if hasattr(obj, "close"):
                obj.close()


def check(panel, job_id):
    with panel.app.app_context():
        job = panel.db.session.get(panel.OperationLog, job_id)
        binding = panel.db.session.get(panel.TaskBinding, job_id)
        if not job or not binding or job.status != "中断" or binding.checked_at:
            return
        record = panel.db.session.get(panel.Credential, job.credential_id)
        if not record or record.subscription_id.lower() != binding.subscription:
            return
        if not panel.TaskBinding.query.filter_by(id=job_id, checked_at=None).update({"checked_at": datetime.utcnow()}):
            panel.db.session.rollback()
            return
        panel.db.session.commit()
        if job.action in ("创建 VM", "删除资源组"):
            report = inspect_group(panel, record, job.target)
        else:
            try:
                vms = panel.get_cached_vm_list(record, 1)
                vm = next((v for v in vms if (v.get("resource_group", "") + "/" + v.get("name", "")).lower()
                           == job.target.lower()), None)
                report = ("实例状态：" + str(vm.get("power_state") or "未知") + " · " +
                          ", ".join(vm.get("public_ips") or [])) if vm else "请同步资源清单并核对目标。"
            except Exception:
                report = "无法核对，请手动同步。"
        job.detail = "面板重启，未重放操作。" + report
        panel.db.session.commit()


def schedule(panel):
    with panel.app.app_context():
        rows = (panel.db.session.query(panel.OperationLog.id)
                .join(panel.TaskBinding, panel.TaskBinding.id == panel.OperationLog.id)
                .filter(panel.OperationLog.status == "中断", panel.TaskBinding.checked_at.is_(None))
                .order_by(panel.OperationLog.id.desc()).all())
    for job_id, in rows:
        try:
            check(panel, job_id)
        except Exception:
            panel.app.logger.warning("任务 #%s 需人工核对", job_id)
