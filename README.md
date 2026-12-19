# <img src="azure/static/azure-100.png" width="38" align="absmiddle" alt=""> Azure 100 Console

**简体中文** · [English](README.en.md) · [Debian 部署与回退](deploy/README.md)

一个自托管的 Azure 管理面板，为手里有几个学生订阅、想把赠金用到学期末的人设计。

关掉一台虚拟机，明天的账单会降到零吗？要看它是否已经解除分配、磁盘还在不在，以及公网 IP 是否依然保留。Azure 100 Console 把这些资源放在同一个订阅下面，让你在动手之前先看清费用和影响。

![实例管理页面，两个演示订阅分别显示余额、月费和虚拟机](docs/images/fleet-zh.png)

## 第一次使用

1. **接入一个订阅。** 在「账号管理」选择微软设备登录，或填写服务主体凭据。先核对订阅 ID，尤其是几个订阅都叫 Azure for Students 的时候。
2. **同步一次实例。** 在「实例管理」查看 VM、IP、磁盘和资源组。重开页面优先读缓存。刚在门户做过更改时，手动同步该订阅即可。
3. **填写赠金余额和有效期。** 免费服务的到期日单独记录。不同订阅的赠金不能互用，顶部合计只方便查看。
4. **先试算，再开机。** 在开机面板选区域、机型、磁盘和网络。配额检查只反映查询时的情况，实际部署仍可能遇到区域容量限制。

## 三个容易看错的数字

| 页面上的数字 | 怎么用 |
| --- | --- |
| 本月已出账 | 来自 Azure Cost Management。数据可能延迟，暂无数据不能当作零费用。 |
| 维持现有资源的月费 | 用当前资源、参考单价和免费权益设置估算。账单里暂时只有 IP 费，也不能证明算力和磁盘一直免费。 |
| 到期前可额外支配的金额 | 从校准余额中预留现有资源开支和安全余额，方便安排第二台 VM、流量或 AI API 的预算。面板不会替你限制消费。 |

![预算规划页面，演示未收到账单时如何单独展示月费估算](docs/images/planner-zh.png)

两张图均来自独立演示数据库。账号、订阅、IP 和金额均为示例。这个例子里，实际账单还没到，但已经可以按现有配置估算月费。

## 在 Debian 12 上安装

准备一台使用 systemd 的服务器。要自动配置 HTTPS，先把域名解析到服务器，放行 TCP 80 和 443。面板只监听本机的 7777 端口，无需开放它。

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates
git clone https://github.com/shinkumiyo/azure-100-console.git
cd azure-100-console
git rev-parse HEAD
less install.sh
sudo bash install.sh 1
```

核对代码后再以 root 运行安装器。按提示配置 Caddy，保存终端显示的**完整安全入口、临时用户名和密码**。直接打开域名根路径会返回 404。首次登录必须更换用户名和密码，再到「账号安全」选择 Passkey 或验证器。网页右上角可以切换中英文。

暂时没有域名时，按安装器提示从自己的电脑建立 SSH 隧道。请勿直接公开 HTTP 服务。已有反代、固定提交安装和回退步骤见[部署指南](deploy/README.md)。

### 维护与迁移

重新登录 SSH 后输入 `az`。当前终端也可以运行 `sudo /usr/local/sbin/az100`。带参数的 `az login` 等命令仍交给 Azure CLI。

| 选项 | 操作 | 选项 | 操作 |
| --- | --- | --- | --- |
| 1 | 安装 | 5 | 配置 Caddy HTTPS |
| 2 | 备份并升级 | 6 | 查看状态或解锁 IP |
| 3 | 查看安全入口 | 7 | 重启 |
| 4 | 重置管理员密码和验证方式 | 8 | 完整卸载 |

同一 IP 在 5 分钟内登录失败 5 次会锁定 999 分钟。更换服务器前，在「系统设置」下载加密 RAR，单独保管备份密码。在新面板完成首次登录后，上传原文件，预览并确认恢复。目标面板必须没有订阅、规划或任务记录。

- **随备份迁移**的有订阅、Azure 授权凭据、余额、成本规划、时区和缓存时长。把备份当作密钥保管。
- **保留目标面板的**管理员账号、密码、验证方式、安全入口、域名和证书。不会移动 Azure 上的实际资源。
- **删除整个资源组**会连同列表未展示的服务一起删除。只想暂停算力时选停机并解除分配。卸载面板不会关闭云资源，费用仍可能继续产生。

## 本地检查

在独立的 Python 3.11 虚拟环境中执行。Windows 使用 `requirements-windows.txt`。

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

如需报告问题，请附上操作步骤、版本和错误编号。请勿公开安全入口、订阅 ID、IP 地址、完整日志、令牌或备份。涉及安全问题请私下联系维护者。

基于 [elunez/azure-manager](https://github.com/elunez/azure-manager) 二次开发，原项目来自 [1injex/azure-manager](https://github.com/1injex/azure-manager)。本项目由社区维护，与微软没有隶属关系。
