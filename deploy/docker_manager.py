#!/usr/bin/python3 -I
"""Azure 100 Console Docker. Root-only lifecycle for Azure 100 Console. Never mount the Docker socket."""
import contextlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

NAME = "azure-100-console"
PROXY = NAME + "-caddy"
LABEL = "io.az100.managed"
HOME = Path("/var/lib") / NAME
ENV = HOME / "panel.env"
STATE = HOME / "state"
MENU = Path("/usr/local/sbin/az100")
PROFILE = Path("/etc/profile.d/az100-menu.sh")
CADDY = "caddy:2-alpine"
MARK = "Azure 100 Console Docker"
TIMEOUT = 180


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, capture=False, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, text=True,
                          stdout=subprocess.PIPE if capture else None, **kwargs).stdout


def docker(*args, **kwargs):
    return run("docker", *args, **kwargs)


def atomic(path, content, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(content.encode())
        os.chmod(tmp.name, mode)
    os.replace(tmp.name, path)


def config():
    require(ENV.is_file() and not ENV.is_symlink(), "找不到 Docker 面板配置")
    result = dict(line.split("=", 1) for line in ENV.read_text().splitlines() if line)
    require(re.fullmatch(r"[a-zA-Z0-9_-]{24,128}", result.get("AZURE_MANAGER_ENTRY", "")),
            "安全入口无效")
    return result


def save_config(entry, host="", public=False):
    flag = "true" if host else "false"
    lines = ["AZURE_MANAGER_ENTRY=" + entry, "AZURE_MANAGER_REQUIRE_ENTRY=true",
             "AZURE_MANAGER_TRUST_PROXY=" + flag, "AZURE_MANAGER_SECURE_COOKIE=" + flag]
    if host:
        lines.append("AZURE_MANAGER_ORIGIN=https://" + host)
    if public and not host:
        lines.append("AZURE_MANAGER_BIND=0.0.0.0:7777")
    atomic(ENV, "\n".join(lines) + "\n")


def helper():
    src = Path(__file__).with_name("console.py")
    return runpy.run_path(str(HOME / "console.py" if Path(__file__) == MENU else src))


def show(local=False):
    helper()["show"](ENV)


def setup_access(first=False):
    ui = helper()
    def apply(mode, value):
        host = domain(value) if value else ""
        with ui["site"](mode, host, caddyfile, HOME) as selected:
            configure(selected, host)
    ui["access_menu"](first, ENV, apply)


def domain(value):
    host = value.strip().lower()
    require(len(host) <= 253 and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})", host),
            "域名不能包含协议、端口或路径")
    return host


def caddyfile(host):
    return ("{\n    admin off\n}\n" + domain(host) + " {\n"
            "    reverse_proxy 127.0.0.1:7777 {\n"
            "        header_up -X-Real-IP\n"
            "        header_up -X-Forwarded-Ssl\n"
            "        header_up -X-Forwarded-Protocol\n    }\n}\n")


def inspect(name):
    names = docker("ps", "-a", "--format", "{{.Names}}", capture=True).splitlines()
    if name not in names:
        return None
    obj, = json.loads(docker("container", "inspect", name, capture=True))
    require(obj["Name"] == "/" + name, "容器名称不匹配")
    return obj


def owned(name, role, legacy=False):
    obj = inspect(name)
    if obj is None:
        return None
    cfg = obj["Config"]
    managed = (cfg.get("Labels") or {}).get(LABEL) == role
    if role == NAME:
        mount = any(m["Source"] == str(STATE) and m["Destination"] == "/root/azure"
                    for m in obj["Mounts"])
        old = (legacy and re.fullmatch(r"az100-local:[0-9a-f]{40}", cfg["Image"])
               and "AZURE_MANAGER_ENTRY=" + config()["AZURE_MANAGER_ENTRY"] in cfg["Env"])
        managed = mount and (managed or old)
    require(managed, "容器不属于本面板，操作已取消：" + name)
    return obj


def panel(image):
    return docker("run", "-d", "--name", NAME, "--label", LABEL + "=" + NAME,
                  "--restart", "unless-stopped", "--stop-timeout", TIMEOUT, "--network", "host",
                  "--env-file", ENV, "-v", str(STATE) + ":/root/azure:z", image,
                  "gunicorn", "--bind", config().get("AZURE_MANAGER_BIND", "127.0.0.1:7777"), "--workers", "1", "--threads", "6",
                  "--timeout", TIMEOUT, "--graceful-timeout", "150", "--umask", "0o077", "app:app",
                  capture=True).strip()


def cli(image, *args, capture=False):
    return docker("run", "--rm", "--log-driver", "none", "--network", "none", "--env-file", ENV,
                  "-v", str(STATE) + ":/root/azure:z", image, "flask", "--app", "app", *args,
                  capture=capture)


def _proxy_fail_reason():
    """Return a concise failure message if the managed Caddy container exited or crash-looped."""
    try:
        state = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Status}} {{.RestartCount}}", PROXY],
            text=True, capture_output=True, timeout=5,
        )
        if state.returncode != 0:
            return None
        parts = state.stdout.strip().split()
        if len(parts) != 2:
            return None
        status, restarts_raw = parts
        restarts = int(restarts_raw) if restarts_raw.isdigit() else 0
        if status not in ("exited", "dead", "restarting") and restarts < 1:
            return None
        logs = subprocess.run(
            ["docker", "logs", "--tail", "15", PROXY],
            text=True, capture_output=True, timeout=5,
        )
        combined = ((logs.stdout or "") + "\n" + (logs.stderr or "")).lower()
        if "address already in use" in combined:
            return "80 / 443 端口已被其他服务占用，请先停止占用进程或选 2 接入现有反向代理。"
        return f"Caddy 代理容器启动失败（status={status}, restarts={restarts}）"
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def ready(host="", tls=False):
    until = time.monotonic() + (130 if tls else 40)
    last_reason = ""
    while time.monotonic() < until:
        try:
            if tls:
                ca_bundle = os.environ.get("CURL_CA_BUNDLE", "").strip()
                cmd = ["curl", "--noproxy", "*", "-sS", "--max-time", "4",
                       "--resolve", host + ":443:127.0.0.1", "-D", "-", "-o", "/dev/null"]
                if ca_bundle and Path(ca_bundle).is_file():
                    cmd += ["--cacert", ca_bundle]
                cmd.append("https://" + host + "/")
                res = subprocess.run(cmd, text=True, capture_output=True)
                if res.returncode == 0 and "x-console-entry: required" in res.stdout.lower():
                    return
                if res.returncode == 0:
                    first = res.stdout.splitlines()[0] if res.stdout.splitlines() else "empty"
                    last_reason = f"status={first[:64]}"
                else:
                    err = (res.stderr or "").strip().splitlines()
                    msg = err[-1][:100] if err else ""
                    last_reason = f"curl={res.returncode}" + (f" ({msg})" if msg else "")
                    if res.returncode == 7:
                        proxy_err = _proxy_fail_reason()
                        if proxy_err:
                            raise RuntimeError(proxy_err)
            else:
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", 7777, timeout=3)) as conn:
                    headers = {"Host": host, "X-Forwarded-Proto": "https"} if host else {}
                    conn.request("GET", "/", headers=headers)
                    res = conn.getresponse()
                    if res.status == 404 and res.getheader("X-Console-Entry") == "required":
                        return
                    last_reason = f"http={res.status}"
        except (OSError, http.client.HTTPException, subprocess.CalledProcessError) as exc:
            last_reason = type(exc).__name__
        time.sleep(1)
    detail = f"（{last_reason}）" if last_reason else ""
    raise RuntimeError(("无法验证 HTTPS 证书或面板安全入口" if tls else "面板启动检查失败") + detail)


def build(src, rev):
    require(re.fullmatch("[0-9a-f]{40}", rev), "请输入完整的 40 位提交号")
    image = "az100-local:" + rev
    print("正在构建面板镜像 " + rev[:10] + "，首次下载依赖可能需要几分钟…", flush=True)
    docker("build", "--quiet", "--build-arg", "AZ100_REVISION=" + rev, "--label", LABEL + "=" + NAME, "-t", image, src, capture=True)
    print("面板镜像构建完成。", flush=True)
    return docker("image", "inspect", "--format", "{{.Id}}", image, capture=True).strip()


def check_menu():
    for path in (MENU, PROFILE):
        require(not path.is_symlink() and (not path.exists() or MARK in path.read_text()),
                "已有其他管理脚本，拒绝覆盖 " + str(path))


def install_menu(src, rev):
    check_menu()
    atomic(HOME / "console.py", (src / "deploy/console.py").read_text())
    atomic(HOME / "shared_caddy.py", (src / "deploy/shared_caddy.py").read_text())
    atomic(HOME / "host_proxy.py", (src / "deploy/host_proxy.py").read_text())
    atomic(HOME / "nginx-location.conf", (src / "deploy/nginx-location.conf").read_text())
    atomic(HOME / "upgrade.py", (src / "deploy/upgrade.py").read_text())
    atomic(MENU, (src / "deploy/docker_manager.py").read_text(), 0o700)
    atomic(PROFILE, (src / "deploy/az100-menu.sh").read_text(), 0o755)
    run("sh", PROFILE, "install")
    atomic(HOME / "REVISION", rev + "\n")


def install(src, rev):
    check_menu()
    require(not HOME.exists() and not HOME.is_symlink() and not inspect(NAME) and not inspect(PROXY),
            "检测到已有数据或容器，拒绝覆盖")
    image = build(src, rev)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 7777))
    HOME.mkdir(mode=0o700, parents=True)
    STATE.mkdir(mode=0o700)
    save_config(secrets.token_urlsafe(32))
    try:
        first_login = cli(image, "bootstrap-admin", capture=True)
        panel(image)
        ready()
        install_menu(src, rev)
    except BaseException:
        current = owned(NAME, NAME)
        if current:
            docker("rm", "-f", current["Id"])
        failed = HOME.with_name(NAME + "-failed-" + secrets.token_hex(5))
        HOME.rename(failed)
        print("初始化失败，保留诊断数据：", failed)
        raise
    try:
        setup_access(first=True)
    except (KeyboardInterrupt, EOFError):
        print("已取消引导，面板已安装。未显示临时密码。运行 /usr/local/sbin/az100 7 重置，再选 4 配置访问。")
        raise SystemExit(130)
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print("面板已安装，访问方式设置失败。", exc)
    helper()["login_summary"](ENV, first_login, "Docker")


def retire(role):
    old = owned(role, role)
    if not old:
        return None
    docker("stop", "-t", TIMEOUT, old["Id"])
    try:
        docker("rename", old["Id"], role + "-previous")
    except BaseException:
        docker("start", old["Id"])
        raise
    return old["Id"]


def restore(role, previous):
    current = owned(role, role)
    if current:
        docker("rm", "-f", current["Id"])
    if previous:
        docker("rename", previous, role)
        docker("start", previous)


def configure(mode, value):
    require(mode in ("1", "2", "3"), "无效的 HTTPS 模式")
    host = "" if mode == "3" else domain(value)
    old = ENV.read_text()
    entry = config()["AZURE_MANAGER_ENTRY"]
    previous = owned(NAME, NAME)
    require(previous, "未找到面板容器")
    image = previous["Image"]
    require(not inspect(NAME + "-previous") and not inspect(PROXY + "-previous"), "请先检查上次操作")
    if mode == "1":
        docker("pull", CADDY)
        cfg = HOME / ("Caddyfile-" + secrets.token_hex(6))
        atomic(cfg, caddyfile(host))
        bind = str(cfg) + ":/etc/caddy/Caddyfile:ro,z"
        docker("run", "--rm", "--network", "none", "-v", bind, CADDY,
               "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile")
        for sub in ("certs", "config"):
            (HOME / sub).mkdir(mode=0o700, exist_ok=True)
    prior_proxy = retire(PROXY)
    try:
        prior = retire(NAME)
    except BaseException:
        if prior_proxy:
            restore(PROXY, prior_proxy)
        raise
    try:
        save_config(entry, host, public=mode == "3")
        panel(image)
        ready(host)
        if mode == "1":
            docker("run", "-d", "--name", PROXY, "--label", LABEL + "=" + PROXY,
                   "--network", "host", "--restart", "unless-stopped", "-v", bind,
                   "-v", str(HOME / "certs") + ":/data:z", "-v", str(HOME / "config") + ":/config:z",
                   CADDY, capture=True)
        if host:
            print("正在验证域名证书和 HTTPS 入口，最多等待约 2 分钟。", flush=True)
            ready(host, True)
    except BaseException:
        print("配置未完成，正在恢复此前的访问方式。")
        if mode == "1" and inspect(PROXY):
            subprocess.run(["docker", "logs", "--tail", "25", PROXY], check=False)
        atomic(ENV, old)
        restore(NAME, prior)
        restore(PROXY, prior_proxy)
        raise
    docker("rm", prior)
    if prior_proxy:
        docker("rm", prior_proxy)


def active_tasks(db_path):
    """Read active operations directly from SQLite without mutating state."""
    import sqlite3
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='operation_log'"
        ).fetchone()
        if not has_table:
            return []
        return conn.execute(
            "SELECT action, target FROM operation_log WHERE status IN ('排队中', '执行中') ORDER BY id DESC LIMIT 10"
        ).fetchall()
    finally:
        conn.close()


def backup_db(db_path):
    """Take a consistent SQLite snapshot before starting an upgraded container."""
    import sqlite3
    if not db_path.is_file():
        return None
    snap_dir = db_path.parent / "pre-upgrade-backups"
    snap_dir.mkdir(mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    snap = snap_dir / f"database.db.pre-upgrade-{stamp}.bak"
    fd = os.open(str(snap), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.close(fd)
    with contextlib.closing(sqlite3.connect(str(db_path))) as src, \
         contextlib.closing(sqlite3.connect(str(snap))) as dst:
        src.backup(dst)
    os.chmod(snap, 0o600)
    snaps = sorted(snap_dir.glob("database.db.pre-upgrade-*.bak"), reverse=True)
    for old_snap in snaps[2:]:
        old_snap.unlink(missing_ok=True)
    return snap


def prune_old_images(keep_ids):
    """Remove older az100-local images, keeping current and previous for rollback."""
    raw = docker("image", "ls", "--no-trunc", "--filter", "label=" + LABEL + "=" + NAME,
                 "--format", "{{.ID}} {{.Repository}}:{{.Tag}}", capture=True)
    keep = {i.strip() for i in keep_ids if i}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        img_id, tag = parts
        if img_id in keep or not re.fullmatch(r"az100-local:[0-9a-f]{40}", tag):
            continue
        try:
            docker("image", "rm", tag)
        except subprocess.CalledProcessError:
            pass


def _stage(step, total, title):
    filled = int(12 * step / total)
    pct = int(100 * step / total)
    bar = "━" * filled + "─" * (12 - filled)
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb":
        print(f"  \033[36m{bar}\033[0m {pct:>3d}%  [{step}/{total}] {title}", flush=True)
    else:
        print(f"  [{step}/{total}] {title}", flush=True)


def upgrade(src, rev, legacy=False):
    check_menu()
    old = owned(NAME, NAME, legacy=legacy)
    require(old and not inspect(NAME + "-previous"), "未找到可升级实例或上次升级未完成")
    db_file = STATE / "database.db"
    _stage(1, 4, "检查运行中任务")
    if os.getenv("AZ100_FORCE_UPGRADE") != "1":
        running = active_tasks(db_file)
        if running:
            summary = "、".join(f"{act}:{tgt}" for act, tgt in running[:3])
            raise RuntimeError(f"检测到 {len(running)} 个运行中或排队中的任务（{summary}），请等待完成后再升级。")
    settings = config()
    menu_files = [MENU, PROFILE] + [HOME / name for name in (
        "console.py", "shared_caddy.py", "host_proxy.py", "nginx-location.conf", "upgrade.py", "REVISION")]
    originals = {path: (path.read_text(), path.stat().st_mode & 0o777) if path.is_file() else None
                 for path in menu_files}
    replacing_menu = False
    _stage(2, 4, "构建新版本镜像（未变更依赖自动命中缓存）")
    image = build(src, rev)
    _stage(3, 4, "停止旧容器、拍摄数据库快照并启动新版本")
    docker("stop", "-t", TIMEOUT, old["Id"])
    try:
        docker("rename", old["Id"], NAME + "-previous")
    except BaseException:
        docker("start", old["Id"])
        raise
    try:
        snap = backup_db(db_file)
        if snap:
            print("已创建升级前数据库快照：", snap.name, flush=True)
        panel(image)
        ready(settings.get("AZURE_MANAGER_ORIGIN", "").split("https://")[-1])
        replacing_menu = True
        install_menu(src, rev)
    except BaseException:
        print("升级失败，尝试恢复原容器。升级前快照位于 state/pre-upgrade-backups/。")
        new = owned(NAME, NAME)
        if new:
            docker("rm", "-f", new["Id"])
        docker("rename", old["Id"], NAME)
        docker("start", old["Id"])
        if replacing_menu:
            for path, previous in originals.items():
                if previous:
                    atomic(path, *previous)
                else:
                    path.unlink(missing_ok=True)
        raise
    _stage(4, 4, "清理旧容器与旧镜像")
    docker("rm", old["Id"])
    prune_old_images({image, old["Image"]})
    print("面板已升级到", rev[:10])


def update():
    runpy.run_path(str(HOME / "upgrade.py"))["update"](HOME, upgrade)


def uninstall():
    check_menu()
    config()
    require(not any(inspect(role + "-previous") for role in (NAME, PROXY)), "存在未完成的操作")
    targets = [owned(role, role) for role in (PROXY, NAME)]
    require(HOME.resolve() == HOME and not any(os.path.ismount(p) for p in [HOME, *HOME.rglob("*")]),
            "数据目录含独立挂载点，请先处理")
    print("永久删除面板、专用 Caddy、证书、数据库、密钥及本地备份。保留 Docker 引擎及云资源。")
    if input("确认完整卸载？[y/N] ").strip().lower() != "y":
        print("已取消卸载。")
        return
    with helper()["site"]("remove", "", caddyfile, HOME):
        pass
    for obj in targets:
        if obj:
            docker("stop", "-t", TIMEOUT, obj["Id"])
            docker("rm", obj["Id"])
    images = docker("image", "ls", "--filter", "label=" + LABEL + "=" + NAME,
                    "--format", "{{.Repository}}:{{.Tag}}", capture=True)
    for tag in images.splitlines():
        if re.fullmatch("az100-local:[0-9a-f]{40}", tag):
            docker("image", "rm", tag)
    shutil.rmtree(HOME)
    if PROFILE.exists():
        run("sh", PROFILE, "remove")
    PROFILE.unlink(missing_ok=True)
    MENU.unlink(missing_ok=True)
    print("卸载完成，重新登录以清除 az 快捷命令。")


def menu(args):
    choice = args[0]
    if choice == "0":
        return
    if choice == "1":
        ready(config().get("AZURE_MANAGER_ORIGIN", "").split("https://")[-1])
        print("容器运行正常，安全入口响应正常。")
        return
    if choice == "3":
        show(local=True)
        docker("exec", NAME, "flask", "--app", "app", "login-info")
        return
    if choice == "8":
        uninstall()
        return
    obj = owned(NAME, NAME)
    require(obj, "未找到面板容器")
    if choice == "2":
        update()
    elif choice == "login-info":
        docker("exec", "-i", obj["Id"], "flask", "--app", "app", "login-info", "--offer")
    elif choice == "7":
        if input("重置管理员密码并清除登录限制、验证方式和会话？[y/N] ").strip().lower() == "y":
            docker("stop", "-t", TIMEOUT, obj["Id"])
            try:
                new_login = cli(obj["Image"], "bootstrap-admin", "--recover", capture=True)
            finally:
                docker("start", obj["Id"])
            ready(config().get("AZURE_MANAGER_ORIGIN", "").split("https://")[-1])
            helper()["login_summary"](ENV, new_login, "")
        else:
            print("已取消重置。")
    elif choice == "4":
        setup_access()
    elif choice == "security":
        if args[1] == "5":
            old = ENV.read_text()
            prior = retire(NAME)
            try:
                atomic(ENV, re.sub(r"(?m)^AZURE_MANAGER_ENTRY=.*$", "AZURE_MANAGER_ENTRY=" + secrets.token_urlsafe(32), old))
                panel(obj["Image"])
                ready(config().get("AZURE_MANAGER_ORIGIN", "").split("https://")[-1])
            except BaseException:
                atomic(ENV, old)
                restore(NAME, prior)
                raise
            docker("rm", prior)
            show()
        elif args[1] == "6":
            docker("exec", obj["Id"], "flask", "--app", "app", "security-policy", "--mode", "readonly")
        elif args[1] == "7":
            docker("exec", obj["Id"], "flask", "--app", "app", "security-policy", "--mode", "standard")
        elif args[1] == "8":
            docker("exec", obj["Id"], "flask", "--app", "app", "security-policy", "--clear-ip-whitelist")
        else:
            docker("exec", obj["Id"], "flask", "--app", "app", "access-report", args[1])
    elif choice == "5":
        print("面板", obj["State"]["Status"])
        proxy = owned(PROXY, PROXY)
        print("Caddy", proxy["State"]["Status"] if proxy else "未配置")
        address = (args[1] if len(args) > 1 else "") if args else input("输入 IP 解锁，回车跳过 > ")
        if address:
            docker("exec", obj["Id"], "flask", "--app", "app", "unlock-ip", "--",
                   str(ipaddress.ip_address(address.strip())))
    elif choice == "6":
        if input("确认已等待任务结束，重启面板？[y/N] ").strip().lower() == "y":
            docker("restart", "-t", TIMEOUT, obj["Id"])
            ready(config().get("AZURE_MANAGER_ORIGIN", "").split("https://")[-1])
            print("已重启")
    else:
        raise RuntimeError("请选择 0 到 8")


def main(args):
    import fcntl
    require(os.geteuid() == 0, "请使用 root 运行")
    os.umask(0o077)
    os.environ["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    os.environ["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    os.environ.pop("DOCKER_CONTEXT", None)
    require(not Path("/etc/azure-manager.env").exists(), "检测到原生部署，拒绝覆盖")
    require(not HOME.is_symlink() and not STATE.is_symlink(), "数据目录异常")
    if not args:
        return helper()["dashboard"](True)
    if args == ["login-info", "--offer"]:
        return menu(args)
    if args == ["5"]:
        return helper()["security"]()
    with open("/run/az100-docker.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args[:1] == ["upgrade"]:
            require(HOME.is_dir(), "未找到 Docker 面板")
            upgrade(Path(__file__).resolve().parents[1], args[1], legacy=True)
        elif args[:1] == ["install"]:
            src = Path(__file__).resolve().parents[1]
            if HOME.exists():
                require(not MENU.exists() and owned(NAME, NAME, legacy=True),
                        "已有部署，请从 az 菜单升级")
                require(input("将升级旧版面板容器，输入 1 继续 > ") == "1", "已取消")
                upgrade(src, args[1], legacy=True)
                show()
            else:
                install(src, args[1])
        else:
            menu(args)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    signal.signal(signal.SIGHUP, signal.default_int_handler)
    try:
        main(sys.argv[1:])
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError, KeyboardInterrupt, EOFError) as exc:
        sys.exit("操作未完成：" + str(exc))
