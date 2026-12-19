# Linux 容器管理 · Container operations

[简体中文](../README.md) · [English](../README.en.md)

安装器在本机 Docker 中构建固定版本的镜像，使用主机网络，Gunicorn 只监听 `127.0.0.1:7777`。容器部署没有原生 `az` 菜单或自动 Caddy 服务。以下命令以 root 执行。

The installer builds a pinned image on the local Docker Engine. It uses host networking and binds Gunicorn to loopback only. Container mode does not install the native menu or Caddy service. Run these commands as root.

## 查看状态和入口 · Status and private URL

```sh
docker ps --filter name=azure-100-console
docker logs --tail 30 azure-100-console
sed -n 's|^AZURE_MANAGER_ENTRY=|http://127.0.0.1:7777/|p' /var/lib/azure-100-console/panel.env
```

在自己的电脑执行以下命令并保持连接。把 `user@server` 换成 SSH 登录地址，打开上一步显示的完整网址。不要把日志和入口公开。

Run the following on your own computer, replacing `user@server` with your SSH destination. Keep it connected and open the full URL printed above. Keep logs and the URL private.

```sh
ssh -N -L 127.0.0.1:7777:127.0.0.1:7777 user@server
```

## 管理员恢复 · Administrator recovery

仅在忘记密码时执行。这会清除验证方式、会话和登录限制，打印新的临时密码。操作前先等任务结束。

Only run this if you have lost access. It clears factors, sessions and login limits, then prints a temporary password. Wait for active tasks to finish first.

```sh
docker exec -it azure-100-console flask --app app bootstrap-admin --recover
```

## 备份和迁移 · Backup and migration

用网页「系统设置」导出加密 RAR，在空面板恢复。完整离线备份需要先停止容器并安全保存整个 `/var/lib/azure-100-console` 目录。该目录包括配置、管理员数据、数据库及主密钥。请勿公开或提交到 Git。

For migration, export an encrypted RAR from Settings and restore it on an empty panel. For a complete offline backup, stop the container and secure the entire `/var/lib/azure-100-console` directory. It contains configuration, administrator data, the database and the master key. Keep it out of Git.

```sh
docker stop -t 180 azure-100-console
# Back up the directory before starting the container again.
docker start azure-100-console
```
