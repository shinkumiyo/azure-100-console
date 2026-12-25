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

从完整源码包安装时，在解压目录执行 `sudo sh setup.sh local docker`，升级已有容器用 `sudo sh setup.sh local upgrade`。

From a trusted source archive, run `sudo sh setup.sh local docker` to install or `sudo sh setup.sh local upgrade` to update an existing installation.

安装器使用 APT、DNF、Zypper、Pacman 或 APK 安装缺失的软件。系统软件源需提供 Docker Engine。systemd 和 OpenRC 支持自动启动，其他环境请先启动本机 Docker。不会清除或替换已有的容器运行时。没有可用软件包时，请按发行版要求配置软件源再重试。

The installer uses APT, DNF, Zypper, Pacman or APK. Configured repositories must provide Docker Engine. It can start Docker with systemd or OpenRC. Other environments need a running local daemon. If the engine is unavailable, configure a suitable package repository and retry.

## 迁移旧版 · Migrate an earlier Docker installation

旧版没有菜单时，先下载加密备份，再运行上方安装命令。脚本核对旧镜像名称、挂载路径和入口，输入 `1` 后才会更新容器。已安装菜单的版本直接选 2。

If your previous Docker install lacks the menu, export an encrypted backup first. Run the installer again and enter `1` after it checks the old image name, mount and private URL. If you already have the menu, use option 2.

## 运维 · Operations

运行 `az`，已有同名命令时可直接运行 `sudo /usr/local/sbin/az100`。选 2 自动检查发布版本，按 1 升级，按 0 取消。更新不生成备份，启动检查失败时尝试切回原容器，不撤销数据库变更。

Type `az`, or use `sudo /usr/local/sbin/az100` if you already have an az command. Choose 2 to check for updates and 1 to proceed or 0 to cancel. No backup is created. Startup failures trigger a container rollback without reverting database changes.

| 按键 / Key | 功能 / Action |
| --- | --- |
| 1 | 检查容器和入口 · Check the container and entry URL |
| 2 | 升级面板 · Update panel |
| 3 | 查看安全入口及管理员用户名 · Show entry URL and administrator username |
| 4 | HTTPS 与公网访问 · HTTPS and public access |
| 5 | 登录记录、IP 封禁和安全入口 · Sign-ins, IP locks and entry URL |
| 6 | 重启面板 · Restart the panel |
| 7 | 重置密码并清除验证方式 · Reset password and remove sign-in factors |
| 8 | 完整卸载 · Remove the deployment |

### HTTPS

域名解析到本机后，选 **4 → 1**。可以复用宿主机上标准或自定义路径的 Caddy。其他代理请先配置本机 HTTPS 反代到 `127.0.0.1:7777`，再选 **4 → 2** 验证。更换域名前先解绑 Passkey。

Choose **4 → 1** to reuse a host Caddy with a standard or custom configuration path, or start a dedicated Caddy container. For another proxy, configure HTTPS on the host and forward to `127.0.0.1:7777` before choosing **4 → 2**. Remove passkeys before changing domains.

公网 HTTP 会暴露密码和会话。启用 **4 → 3** 前，请将 7777 端口限制为自己的 IP。启用 HTTPS 后，面板将恢复本机监听。

Public HTTP exposes passwords and sessions. Restrict port 7777 to your IP before enabling **4 → 3**. HTTPS restores loopback-only access.

### 数据与卸载 · Data and removal

`/var/lib/azure-100-console` 保存配置、数据库、密钥和证书。请将加密 RAR 另存到服务器之外。输入 `Y` 后将删除专用容器、菜单和上述目录，不卸载 Docker，不清理其他项目或删除 Azure 云资源。共享 Caddy 镜像会保留。

`/var/lib/azure-100-console` contains configuration, database, keys and certificates. Keep an encrypted RAR off the host. Confirming `Y` deletes the panel containers, menu and this directory. Docker Engine, the shared Caddy image, unrelated projects and Azure resources remain.

### 诊断 · Diagnostics

```sh
docker ps -a --filter name=azure-100-console
docker logs --tail 30 azure-100-console
docker logs --tail 30 azure-100-console-caddy
```

不要公开日志、入口、备份或环境文件。Keep logs, private URLs, backups and environment files private.
