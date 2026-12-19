# <img src="azure/static/azure-100.png" width="38" align="absmiddle" alt=""> Azure 100 Console

**简体中文** · [English](README.en.md) · [部署与回退](deploy/README.md) · [常见问题](#常见问题)

自托管的 Azure 多订阅管理面板。集中管理虚拟机、公网 IP 和磁盘，按订阅核对账单、规划学生赠金。

## Linux 一键安装

在服务器的 SSH 终端执行下面**任意一条**命令。使用 root 或有 sudo 权限的账号。安装器会自动安装依赖，无需手动配置运行环境。

### 默认安装 · curl

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

**或使用 wget**

```bash
wget -O az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

默认在使用 systemd 和 APT、DNF、Zypper 或 Pacman 的主机上安装原生服务。其他环境自动尝试 Docker 部署。

### Docker 安装

想直接使用 Docker，请只运行下面这条命令。原生版和容器版共用端口与管理菜单，同一台主机选一种即可。

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

缺少 Docker 时，脚本会通过已配置的系统软件源尝试安装并启动引擎。已有可用的本机 Docker 会直接复用。面板与 Caddy 分别运行，提供相同的 `az` 菜单。[wget 命令、旧版迁移和容器管理](deploy/containers.md)

可先[查看安装代码](setup.sh)。端口 **7777 只供本机访问**，无需在防火墙或 Azure 安全组开放。

### 首次登录

1. **配置域名。** 安装时输入已解析到服务器的域名，Caddy 会申请证书。请确保 TCP 80 和 443 可用。没有域名可按回车跳过。
2. **保存完整入口。** 终端会打印随机用户名、临时密码和带随机路径的地址。使用 HTTPS 时直接打开完整地址。暂时没有域名时，先在个人电脑上运行终端提示的 SSH 隧道命令。
3. **更换凭据。** 首次登录必须同时更改用户名和密码。启用固定 HTTPS 域名后，建议在「账号安全」绑定 Passkey 或验证器。右上角可切换语言。

## 使用指南

### 接入订阅与管理实例

在「账号管理」通过微软设备码登录，或添加服务主体。多个账号都叫 Azure for Students 时，先核对订阅 ID，再为每个订阅设置容易辨认的名称。

打开「实例管理」，点击订阅卡片上的「同步实例」。页面优先显示缓存，刚在 Azure 门户做过修改时，只需刷新对应订阅。

![实例管理，查看两个订阅的余额、虚拟机和公网 IP](docs/images/fleet-zh.png)

| 我想做什么 | 在哪里操作 | 需要留意 |
| --- | --- | --- |
| 创建 VPS | 开机面板 → 选择订阅、区域和机型 → 试算 | 配额充足也可能遇到区域缺货 |
| 暂停算力计费 | 实例管理 → 停机并解除分配 | 保留的磁盘和公网 IP 仍可能计费 |
| 更换 IPv4 | 实例管理 → 更换 IPv4 | 现有连接会断开，记得更新 DNS 和访问白名单 |
| 清理闲置资源 | 展开附属资源，逐项核对 IP 和磁盘 | 整组删除会永久移除组内所有服务，包括面板没列出的资源 |

### 核对账单与规划赠金

在「费用概览」选择订阅，分别填写**赠金余额、赠金到期日和免费权益到期日**。各订阅独立结算，汇总余额不能跨订阅使用。

![预算规划，实际账单尚未返回时仍可查看现有资源月费和预计可用预算](docs/images/planner-zh.png)

图中本月账单显示「暂无数据」，而维持现有资源预计每月花费 **$3.65**。前者来自 Azure Cost Management，可能延迟。后者根据资源清单、参考价格和免费权益设置计算。即使目前只看到 IP 费用，也要单独核对算力和磁盘的免费资格。

两张截图均使用虚构数据。预算预留可用于评估再开一台 VM 或使用 AI API 的余量，不能限制 Azure 实际扣费。

## 日常维护

安装完成后重新登录 SSH，输入 `az`。当前终端可直接执行 `sudo /usr/local/sbin/az100`。带参数的 `az login` 等命令仍交给 Azure CLI。

| 选项 | 操作 | 选项 | 操作 |
| --- | --- | --- | --- |
| 1 | 首次安装 | 5 | 配置 Caddy 自动 HTTPS |
| 2 | 备份并升级 | 6 | 查看状态或解锁 IP |
| 3 | 查看安全入口 | 7 | 重启面板 |
| 4 | 重置管理员密码和验证方式 | 8 | 完整卸载 |

**升级前**等待后台任务结束，并下载一份加密备份。选 2 升级。原生版提示输入仓库时填 `shinkumiyo/azure-100-console`。两种部署都使用[提交记录](https://github.com/shinkumiyo/azure-100-console/commits/main/)中的完整 40 位 SHA。容器版请看[容器管理](deploy/containers.md)。

## 常见问题

**打开域名为什么是 404？**

根路径默认隐藏登录页。在服务器输入 `az` 选 3，找回完整地址。不要把安全入口或登录截图发到公开 Issue。

**密码忘了，或者 IP 被锁了？**

选 4 重置管理员凭据，选 6 解锁 IP。同一 IP 在 5 分钟内失败 5 次会锁定 999 分钟。

**换服务器能带走什么？**

在「系统设置」下载加密 RAR。新面板先完成首次登录，再上传原文件、预览并确认恢复。目标面板必须没有订阅、规划或任务记录。备份包含 Azure 授权凭据、余额、规划、时区和缓存设置，请单独保管备份密码。目标面板的管理员账号、密码、验证方式、安全入口、域名和证书保持不变。

**卸载会停止 Azure 扣费吗？**

不会。卸载清理本机面板，云上资源继续存在。请先在门户核对需要保留的资源。

---

Azure 100 Console 是独立社区项目，与微软没有隶属关系。
