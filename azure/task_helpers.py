"""Pure stateless helpers for task output redaction, troubleshooting hints, and IP parsing."""
import re


def safe_task_text(value):
    # Legacy task summaries embedded a generated login before the IP / zone suffix.
    if not isinstance(value, str):
        return value
    return re.sub(r"VM 登录凭据：用户名 [^，\n]*，密码 [^（\s]*", "VM 已创建，登录信息请查看凭条", value)


def redact_task_tree(value):
    if isinstance(value, dict):
        return {k: redact_task_tree(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_task_tree(v) for v in value]
    return safe_task_text(value)


def troubleshoot_hints(raw_text):
    """Extract readable Chinese troubleshooting hints from common Azure failure strings."""
    raw = str(raw_text or "")
    low = raw.lower()
    if "without authenticating through mfa" in raw or "mfaforazure" in low:
        return "微软 MFA 策略拦截：当前设备码令牌未包含二次验证凭证（amr=['mfa']）。请勾选“要求通过 MFA”并用无痕窗口重登，或切换服务主体凭据。"
    if "invalidtagname" in low or "reserved: 'microsoft,azure,windows'" in low:
        return "标签保留字限制：Azure 禁止 Tag 键名以 microsoft/azure/windows 开头。请确认系统已升级至 azmgr-rules 标签并清理此前残留组。"
    if "quota" in low or "exceeded" in low:
        return "配额不足：当前区域或机型系列 vCPU 配额已满（学生号单区通常限 6 核）。请在开机面板点「一键查允许区配额」换区或选小核数机型。"
    if "skunotavailable" in low or "allocationfailed" in low or "sufficient capacity" in low or "capacity" in low:
        return "机房算力库存或系列限制（AllocationFailed / SkuNotAvailable）：当前区域该机型无空余宿主机容量，且本次未启动出 VM（新版本遇到此类明确拒绝已自动清理新建的资源组与公网 IP；已有残留组也可在列表或凭条内一键删除）。建议换用本区其它备选机型（如 B2ts_v2 / D2as_v5）或点顶部绿色允许区域切换地区。"
    if "requestdisallowedbypolicy" in low or "disallowed by policy" in low:
        return "区域策略限制：当前订阅只允许部署在微软策略放行的几个指定区域，请点选顶部绿标允许区域。"
    if "429" in low or "toomanyrequests" in low or "rate" in low or "限流" in raw:
        return "接口请求频率受限（429）：Azure 或本面板处于冷却保护期，请等待倒计时结束后重试。"
    if "已存在" in raw and "资源组" in raw:
        return "同名资源组已存在：如果这是上次建机失败留下的空组/残余组，可直接在列表点「删资源组」清理后重开。"
    if "conflict" in low or "beingdeleted" in low or "deprovisioning" in low:
        return "资源状态冲突（正在删除或更新中）：Azure 上一个操作尚未完全释放，等待 15-30 秒后重试即可。"
    return "可查看下方原始异常定位卡点；若建机停在建网/配额阶段且留下了空组，可点「删资源组」一键清理。"


def capacity_miss_reason(err_text):
    low = str(err_text or "").lower()
    if "zonalallocationfailed" in low:
        return "ZonalAllocationFailed（可用区无容量）"
    if "allocationfailed" in low or "sufficient capacity" in low:
        return "AllocationFailed（机房物理余量不足）"
    if "skunotavailable" in low:
        return "SkuNotAvailable（该区机型停售/受限）"
    if "overconstrainedallocationrequest" in low:
        return "OverconstrainedAllocationRequest（约束无匹配算力）"
    return ""


def extract_ips_from_detail(detail):
    text_val = str(detail or "")
    ipv4_m = re.search(r"公网 IPv4：([0-9.]+)", text_val)
    ipv6_m = re.search(r"公网 IPv6：([0-9a-fA-F:]+)", text_val)
    return (ipv4_m.group(1) if ipv4_m else "", ipv6_m.group(1) if ipv6_m else "")
