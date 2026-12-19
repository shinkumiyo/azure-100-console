# Azure 100 Console · Linux 原生部署

[快速安装](../README.md#linux-一键安装) · [容器管理](containers.md)

原生服务需要 systemd。安装器识别 APT、DNF、Zypper 和 Pacman，使用系统软件源安装依赖。运行环境不兼容时，安装器会用 uv 在当前发行目录内单独准备运行环境。需要访问 GitHub、系统软件源和 PyPI。请先更新本机的软件源配置。

首次交互安装会提示配置 Caddy。提前将域名解析到 VPS 并放行 TCP 80 和 443。面板仅监听 127.0.0.1:7777。

## 审阅后安装

在已下载的项目目录中执行 `sudo bash install.sh 1`。如需固定版本，可手动指定已审阅的 40 位提交号。以下命令用于已安装 Git 和 curl 的服务器。

```bash
repo=shinkumiyo/azure-100-console
rev=82ba704e29bf4b2a04e2cc60288973ce54807703
curl -fsSL "https://raw.githubusercontent.com/$repo/$rev/install.sh" -o install.sh &&
less install.sh &&
sudo bash install.sh 1 "$repo" "$rev"
```

## 首次登录

保存终端显示的随机用户名和临时密码。在安装提示中输入域名，等待 Caddy 验证成功后，直接打开终端显示的完整 HTTPS 安全入口，无需 SSH 隧道。避免截屏或将终端输出转存到公开日志。

直接访问根路径返回 404 和入口查询说明。首次登录必须修改用户名和临时密码。旧弱密码登录后必须改密。使用 12–256 个字符，至少 6 个不同字符，包含大写字母、小写字母、数字、符号中至少三类，不得重复相同片段。

### 备用访问方式

没有域名或已有外部反代时可回车跳过。非交互安装自动跳过，升级保留现有配置。稍后从菜单 5 配置 HTTPS。在本机模式下如需临时访问，在个人电脑执行下方命令，替换 SSH 账号与服务器地址。

~~~bash
ssh -N -L 127.0.0.1:7777:127.0.0.1:7777 user@server
~~~

保持 SSH 在线，用浏览器打开安装器显示的完整地址。不要将面板 HTTP 端口映射到公网。

## 运维菜单

重新登录 SSH 后，在加载 /etc/profile.d 的交互式登录 Shell 输入 `az`，再按数字选择，0 退出。仅无参数的 `az` 打开菜单，`az login` 等命令仍交给 Azure CLI。首次安装的当前终端或未加载 /etc/profile.d 的 Shell 可执行 `sudo /usr/local/sbin/az100`。root 无需 sudo。

| 选项 | 功能 |
| --- | --- |
| 1 | 首次安装，拒绝覆盖现有部署 |
| 2 | 备份并升级。等待后台任务结束，再输入已审阅的 GitHub 仓库和 40 位提交哈希，或在新版源码目录执行 `sudo bash install.sh 2` |
| 3 | 查看安全入口和 SSH 隧道命令 |
| 4 | 管理员恢复，输入 RESET 后重新生成临时密码，注销会话、清除登录限制和验证方式 |
| 5 | Caddy 自动 HTTPS 反向代理。也可接入已有反代或恢复 SSH 隧道 |
| 6 | 查看状态，或输入指定 IP 解锁 |
| 7 | 确认后重启面板 |
| 8 | 完整卸载。先移除站点对 azure-manager.conf 的引用。输入 UNINSTALL 后永久删除面板程序、专用服务账号、服务、菜单、数据库、密钥、配置和本机面板备份，不自动备份。不会删除 Azure 云资源，可能继续计费。 |

同一 IP 在 5 分钟内失败 5 次，锁定 999 分钟。SSH 隧道用户可能共用回环 IP。另有跨 IP 的账号保护，15 分钟内失败 10 次锁定账号 15 分钟。仅解除 IP 锁定不影响账号锁定。

## Caddy 自动 HTTPS 反向代理

1. 将独立域名的 A 记录指向 VPS。若存在 AAAA 记录，IPv6 也必须能访问本机。放行入站 TCP 80 和 443，保持 7777 仅本机访问。更换域名前先解绑 Passkey。
2. 输入 `az`，选 **5 · Caddy 自动 HTTPS 反向代理**，按回车选择默认的 1，输入域名，如 `panel.example.org`。不要带协议、端口或路径。
3. 脚本优先使用系统已有的 Caddy，否则尝试从发行版软件源获取，在独立的 azure-manager-caddy.service 中运行。Caddy 自动申请和续签证书，并将 HTTP 跳转到 HTTPS。首次访问直接使用菜单显示的完整 **HTTPS** 地址，不要用 HTTP 发送安全入口。
4. 脚本通过本机 443 验证域名证书和面板响应，最长约两分钟。失败时尝试恢复旧配置。通过 `sudo journalctl -u azure-manager-caddy -n 50` 检查错误。外网可达性需另外确认。

专用 Caddy 不接管系统 caddy.service 或 /etc/caddy/Caddyfile。80 或 443 被占用时使用手动模式。再次运行选项 5 → 1 可更新专用 Caddy 二进制，证书续签不需要此操作。切回 SSH 隧道前先停用外部反代，选择 5 → 3 并输入 SSH。完整卸载会移除面板专用 Caddy 和证书数据。

从未包含 Caddy 的旧版本升级时，请从新版项目目录运行 `sudo bash install.sh 2`，使新安装器和辅助脚本一同生效。

## 手动反代与登录验证

使用独立域名和有效证书。在同机 Nginx 的 HTTPS server 块内引入以下配置。安全入口会出现在首次请求路径中，反代和上游网关均应避免记录原始入口路径。不要信任外部传入的转发头。

~~~nginx
include /etc/nginx/snippets/azure-manager.conf;
~~~

先用 `sudo nginx -t` 检查。在 `az` 菜单选择 5 → 2 输入固定域名后再启用该反代。主菜单选择 3 查看新地址。手动模式不会申请证书或修改现有站点。更换域名前请先解绑 Passkey。

绑定或关闭登录验证须通过已配置的 HTTPS 域名访问“系统设置 → 账号安全”。HTTP 下仅显示状态，已启用的验证器仍会在登录时要求动态码。两种方式可选其一。Passkey 使用设备验证，也允许密码登录。验证器 2FA 强制要求密码和动态码，服务器与手机需校时。绑定二维码有效 3 分钟。失去设备时通过服务器终端恢复。

## 从 VPS A 迁移到 VPS B

1. 在 A 的「设置 → 备份与恢复 → 备份」验证管理员身份，另设备份密码，下载 RAR 文件。请将备份和密码分开保管。只导入自己导出的文件。
2. 在 B 安装相同版本，配置自己的 HTTPS 和安全入口。用 B 的临时账号登录，先更换初始用户名和临时密码。不要提前添加订阅。
3. 在 B 的「设置 → 备份与恢复 → 恢复」选择电脑中的原始 RAR，输入导出时的备份密码并预览。无需解压、SSH 上传或执行 az 命令。
4. 核对订阅与规划数量，五分钟内输入 **B 当前的管理员密码**，已启用验证器时还要输入动态码。确认恢复后手动同步实例。若微软授权已经失效，请重新授权。验证完成后再处理 A。

| 数据 | 恢复行为 |
| --- | --- |
| 订阅账号、Azure 授权信息、余额及成本规划 | 导入 B，使用 B 的主密钥重新加密凭据 |
| 显示时区、缓存有效期 | 覆盖 B 的相应偏好 |
| 管理员账号和密码、Passkey、验证器、入口、会话、主密钥、证书、域名 | 只使用 B 的配置 |
| VM 登录密码、默认脚本、任务日志、登录记录、缓存快照 | 不导出 |
| 云资源 | 不迁移、不创建、不删除，原有计费不变 |

网页只接收本面板生成的迁移包，上限 64 MB。RAR 容器内的 azure-100.azm 使用独立密码、scrypt 和 AES-256-GCM 加密。它不是 WinRAR 的密码模式，解压不会得到明文数据库。密码遗失无法恢复。只允许导入到无订阅、无规划、无任务历史的目标面板。导入使用数据库事务。

服务器在数据库同级 panel-backups 目录保留最多 10 份副本。达到上限后仍可下载，不再另外保存。完整卸载会删除本机副本。使用手动 Nginx 反代时同步更新迁移上传限制。

### 旧版 .azbk 完整快照

旧版文件包含数据库和主密钥，**含原管理员密码哈希和验证器绑定**，不能通过网页作为迁移包导入。仅可在可信服务器离线解密到不存在的新目录。请优先从仍可运行的旧面板升级后重新导出 RAR。

~~~bash
sudo /opt/azure-manager/.venv/bin/python /opt/azure-manager/azure/panel_backup.py /root/backup.azbk /root/az100-restored
~~~

## 数据与回退

程序放在 /opt/azure-manager/releases，current 指向当前版本。数据库与主密钥位于 /var/lib/azure-manager，安全入口和 HTTPS 配置在 /etc/azure-manager.env。保留单个 Gunicorn 工作进程。备份含敏感数据，应加密离线保存。

升级前停服备份到 /var/backups/azure-manager/ 下的时间目录。失败时先停止服务，另存当前数据。将备份中的 azure-manager 目录、azure-manager.env、azure-manager.service 分别还原到 /var/lib、/etc、/etc/systemd/system，保留文件属主和权限。将 current 重新指向 previous 文件中的旧版本，执行 `sudo systemctl daemon-reload` 和 `sudo systemctl start azure-manager`。检查 `sudo journalctl -u azure-manager -n 50` 和入口。回退不会撤销已提交的 Azure 操作。

旧手工部署请先停服并完整备份。全新安装后停服，再恢复原数据库及对应 .master-key，保留目录 0700、文件 0600 和 azure-manager 属主。若原来使用环境变量密钥，需为新服务和 CLI 提供相同密钥。旧账号首次进入安全入口需改密。不要复制开发环境的 .venv、测试截图或整个 Git 目录。
