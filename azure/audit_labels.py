"""Display labels only. Keep the underlying event record intact."""

LABELS = {
    "telegram": ("Telegram 通知", "Telegram alerts"),
    "已更新 Telegram 设置": ("已更新 Telegram 设置", "Telegram settings updated"),
    "已解除 Telegram 绑定": ("已解除 Telegram 绑定", "Telegram disconnected"),
    "同一订阅和配置，已使用近期 Passkey 验证": ("同一订阅和配置，已使用近期 Passkey 验证", "Recent passkey check used for the same subscription and configuration"),
    "auth": ("登录安全", "Sign-in"),
    "authz": ("身份验证", "Verification"),
    "anomaly": ("异常防护", "Protection"),
    "policy": ("安全策略", "Policy"),
    "session": ("在线设备", "Session"),
    "key": ("密钥管理", "Keys"),
    "export_backup": ("下载备份", "Download backup"),
    "restore_backup": ("恢复备份", "Restore backup"),
    "recover_admin": ("重置管理员", "Reset administrator"),
    "renew_initial": ("重新生成临时密码", "Renew temporary password"),
    "change_security": ("修改安全设置", "Change security settings"),
    "create_vm": ("创建实例", "Create VM"),
    "vm_power": ("启动或停止实例", "Start or stop VM"),
    "vm_network": ("调整网络", "Change network"),
    "open_ports": ("开放端口", "Open ports"),
    "view_receipt": ("查看开机凭条", "View deployment receipt"),
    "delete_resource": ("删除资源", "Delete resource"),
    "ip_whitelist": ("检查 IP 白名单", "Check IP allowlist"),
    "update_policy": ("更新安全策略", "Update policy"),
    "cli_policy": ("从终端更新策略", "Update policy from CLI"),
    "revoke_one": ("注销设备", "Sign device out"),
    "revoke_others": ("注销其他设备", "Sign other devices out"),
    "rotate_master_key": ("轮换主密钥", "Rotate master key"),
    "none 内联二次验证通过": ("已验证管理员密码", "Administrator password verified"),
    "totp 内联二次验证通过": ("验证器身份验证通过", "Authenticator verification passed"),
    "一次性授权票据校验通过": ("本次操作已通过验证", "Operation verified"),
    "已签发 Passkey 一次性授权票据": ("Passkey 已确认，等待提交操作", "Passkey verified, awaiting submission"),
    "Passkey 用户缺少一次性 Passkey 授权票据": ("未完成本次 Passkey 验证，请重新提交并在设备上确认。", "Submit again and confirm with your passkey."),
    "通过 VPS 本地 CLI 重置管理员密码、清除验证方式并注销全部会话":
        ("已从服务器重置密码，清除验证方式并注销所有设备。", "Password reset from server. Factors cleared and all devices signed out."),
    "本机重新生成首次登录临时密码": ("已重新生成临时密码，原密码失效。", "New temporary password issued. Previous password revoked."),
}


def label(value):
    return LABELS.get(value, (value, ""))
