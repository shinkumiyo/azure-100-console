# Web 与 Azure 执行服务隔离设计（P0-1）

> **实验性功能。** 标准安装使用单进程。当前 Web 仍需读取凭据和主密钥，执行端独立数据库只存储策略与授权消费记录。示例部署尚未实现凭据隔离，不要将它作为生产密钥保护方案。不要通过放宽数据库、密钥或 socket 的公共访问权限来解决连接问题。

## 1. 目标与边界

默认单进程部署仍然保持兼容（Windows 本地调试与既有原生/Docker 部署不受影响）。当配置 `AZURE_MANAGER_EXECUTOR_SOCKET` 时，敏感云端写操作通过独立进程 `azure/executor_service.py` 执行：

```text
浏览器 → Caddy HTTPS → Web 进程（azure-manager） → 本地受限 IPC（0600 Unix Socket） → Executor 进程（azure-exec） → Azure API
```

- **允许列表**：Executor 仅接受 `vm_start`、`vm_stop`、`vm_change_ip`、`vm_nsg`、`vm_ipv6`、`vm_create`、`vm_delete_rg`、`disk_delete`、`ip_delete`。
- **禁止字段**：拒绝任何包含 `command`、`url`、`endpoint`、`path`、`authenticated`、`client_secret`、`token`、`master_key` 等字段的请求。
- **独立校验**：Executor 不信任 Web 传来的已认证标记，直接基于数据库状态核验：
  - `credential_id` 与 `subscription_id` 严格一致；
  - `security_policy.mode` 不是 `readonly`，且未处于异常暂停期；
  - `NetworkWatcherRG` 删除保护与资源名正则校验；
  - 高危操作（以及 `strict` 模式下的写操作）必须携带有效且未消费的 `operation_grant` 票据，并通过 `BEGIN IMMEDIATE` 原子消费（参数摘要 `params_hash` 必须完全一致）；
  - `vm_create` 独立校验单订阅并发创建上限与每日创建上限。
- **诚实的安全边界**：如果攻击者取得了同一台 VPS 的 `root` 权限，操作系统进程隔离无法阻止其读取主密钥或劫持 Executor。本隔离架构的目标是降低 Web 层 0day / 漏洞直接泄露全部 Azure 凭据的风险。

## 2. 兼容性与迁移说明

1. **当前阶段**：代码已完成 IPC 协议、白名单校验、独立数据库策略/票据核验、systemd unit 示例（`deploy/azure-executor.service`）和双容器 Compose 示例（`deploy/docker-compose.isolated.yml`）。
2. **分库防重放与独立策略账本**：现已支持 `AZURE_MANAGER_EXECUTOR_DB` 指向执行端独立 SQLite 文件。在该模式下：
   - `executor_consumed_grants` 记录所有已消费票据摘要，即使 Web 进程篡改自身数据库重置 `consumed_at = NULL` 也无法重放。
   - `executor_policy` 保存执行端本地策略（仅支持本地 CLI `python executor_service.py --set-mode readonly|standard|strict` 修改，Web 端无法放宽）。
   - 执行端与 Web 端最终采用最严策略（`readonly > strict > standard`）及较小的创建上限。
3. **测试验证**：本地测试已使用 `127.0.0.1` 环回 TCP + 共享 HMAC 密钥模式及双数据库（`web.db` + `exec.db`）验证白名单拒绝、伪造字段拦截、票据篡改/重放拒绝、Web 篡改 `consumed_at`/`mode` 绕过拦截及合法授权执行；Linux 生产环境仅允许权限为 `0600` 的 Unix Socket（目录 `0700`）。
