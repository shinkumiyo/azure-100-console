# Docker · Azure 100 Console

[简体中文](../README.md) · [English](../README.en.md)

## 安装 · Install

在 Linux 服务器上任选一条。原生版和容器版不能共用一台主机。使用 root 或 sudo 账号。

Run one command on a Linux server as root or with sudo. Use one deployment per host.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

```bash
wget -O az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

安装器使用 APT、DNF、Zypper、Pacman 或 APK 安装缺失的软件。系统软件源需提供 Docker Engine。systemd 和 OpenRC 支持自动启动，其他环境请先启动本机 Docker。不会清除或替换已有的容器运行时。没有可用软件包时，请按发行版要求配置软件源再重试。

The installer uses APT, DNF, Zypper, Pacman or APK. Configured repositories must provide Docker Engine. It can start Docker with systemd or OpenRC. Other environments need a running local daemon. If the engine is unavailable, configure a suitable package repository and retry.

## 迁移旧版 · Migrate an earlier Docker installation

旧版没有菜单时，先下载加密备份，再运行上方安装命令。脚本核对旧镜像名称、挂载路径和入口，输入 `UPGRADE` 后才会停机备份、更新容器。已安装菜单的版本直接选 2。

If your previous Docker install lacks the menu, export an encrypted backup first. Run the installer again and enter `UPGRADE` after it checks the old image name, mount and private URL. If you already have the menu, use option 2.

## 运维 · Operations

重新登录 SSH 后运行 `az`，或直接运行 `sudo /usr/local/sbin/az100`。升级时填写本仓库的 40 位提交号。新版启动检查失败时尝试恢复旧容器和数据。

Reconnect over SSH and type `az`, or use `sudo /usr/local/sbin/az100`. Upgrades take a full 40-character commit SHA from this repository. A failed startup check triggers rollback to the old container and data.

| 按键 / Key | 功能 / Action |
| --- | --- |
| 1 | 安装，已有部署拒绝覆盖 · Install with overwrite protection |
| 2 | 停机备份并升级 · Back up and upgrade |
| 3 | 查看安全入口 · Show private URL |
| 4 | 重置管理员和验证方式 · Reset credentials and factors |
| 5 | 自动 Caddy、已有反代或 SSH · Automatic Caddy, existing proxy or SSH |
| 6 | 状态与 IP 解锁 · Status and IP unlock |
| 7 | 重启面板 · Restart the panel |
| 8 | 完整卸载 · Remove the deployment |

### HTTPS

将域名指向服务器，确保 TCP 80 和 443 可用。选 5 → 1，输入域名，不含协议和路径。专用 Caddy 容器会申请和续签证书。端口已被其他反代占用时选 5 → 2，反代到 `127.0.0.1:7777`。只有本机可访问面板后端。切换域名前先解绑 Passkey。

Point the domain at your server and make TCP 80 and 443 available. Choose 5 → 1 and enter the bare domain. The dedicated Caddy container obtains and renews certificates. For an existing reverse proxy, choose 5 → 2 and forward to `127.0.0.1:7777` on the host. Remove passkeys before changing domains.

### 数据与卸载 · Data and removal

`/var/lib/azure-100-console` 保存配置、数据库、密钥、证书和升级前备份。请将加密 RAR 另存到服务器之外。输入 `UNINSTALL` 后将删除专用容器、菜单和上述目录，不卸载 Docker，不清理其他项目或删除 Azure 云资源。共享 Caddy 镜像会保留。

`/var/lib/azure-100-console` contains configuration, database, keys, certificates and upgrade backups. Keep an encrypted RAR off the host. Confirming `UNINSTALL` deletes the panel containers, menu and this directory. Docker Engine, the shared Caddy image, unrelated projects and Azure resources remain.

### 诊断 · Diagnostics

```sh
docker ps -a --filter name=azure-100-console
docker logs --tail 30 azure-100-console
docker logs --tail 30 azure-100-console-caddy
```

不要公开日志、入口、备份或环境文件。Keep logs, private URLs, backups and environment files private.
