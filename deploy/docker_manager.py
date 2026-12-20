#!/usr/bin/python3 -I
"""Azure 100 Console Docker. Root-only lifecycle for Azure 100 Console. Never mount the Docker socket."""
import contextlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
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
REPO = "https://github.com/shinkumiyo/azure-100-console.git"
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


def save_config(entry, host=""):
    flag = "true" if host else "false"
    lines = ["AZURE_MANAGER_ENTRY=" + entry, "AZURE_MANAGER_REQUIRE_ENTRY=true",
             "AZURE_MANAGER_TRUST_PROXY=" + flag, "AZURE_MANAGER_SECURE_COOKIE=" + flag]
    if host:
        lines.append("AZURE_MANAGER_ORIGIN=https://" + host)
    atomic(ENV, "\n".join(lines) + "\n")


def show(local=False):
    settings = config()
    origin = settings.get("AZURE_MANAGER_ORIGIN")
    if not origin and not local:
        print("面板仅监听本机。执行 /usr/local/sbin/az100 5 配置 HTTPS：1 自动 Caddy，2 已有反代。")
        return
    if not origin:
        print("在个人电脑建立隧道：ssh -N -L 127.0.0.1:7777:127.0.0.1:7777 user@server")
    print("安全入口", (origin or "http://127.0.0.1:7777") + "/" + settings["AZURE_MANAGER_ENTRY"])


def domain(value):
    host = value.strip().lower()
    require(len(host) <= 253 and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host),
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
                  "gunicorn", "--bind", "127.0.0.1:7777", "--workers", "1", "--threads", "6",
                  "--timeout", TIMEOUT, "--graceful-timeout", "150", "--umask", "0o077", "app:app",
                  capture=True).strip()


def cli(image, *args):
    docker("run", "--rm", "--log-driver", "none", "--network", "none", "--env-file", ENV,
           "-v", str(STATE) + ":/root/azure:z", image, "flask", "--app", "app", *args)


def ready(host="", tls=False):
    until = time.monotonic() + (130 if tls else 40)
    while time.monotonic() < until:
        try:
            if tls:
                headers = run("curl", "--noproxy", "*", "-s", "--max-time", "4",
                              "--resolve", host + ":443:127.0.0.1", "-D", "-", "-o", "/dev/null",
                              "https://" + host + "/", capture=True)
                if "x-console-entry: required" in headers.lower():
                    return
            else:
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", 7777, timeout=3)) as conn:
                    headers = {"Host": host, "X-Forwarded-Proto": "https"} if host else {}
                    conn.request("GET", "/", headers=headers)
                    res = conn.getresponse()
                    if res.status == 404 and res.getheader("X-Console-Entry") == "required":
                        return
        except (OSError, http.client.HTTPException, subprocess.CalledProcessError):
            pass
        time.sleep(1)
    raise RuntimeError("无法验证 HTTPS 证书或面板安全入口" if tls else "面板启动检查失败")


def build(src, rev):
    require(re.fullmatch("[0-9a-f]{40}", rev), "请输入完整的 40 位提交号")
    image = "az100-local:" + rev
    docker("build", "--label", LABEL + "=" + NAME, "-t", image, src)
    return docker("image", "inspect", "--format", "{{.Id}}", image, capture=True).strip()


def check_menu():
    for path in (MENU, PROFILE):
        require(not path.is_symlink() and (not path.exists() or MARK in path.read_text()),
                "已有其他管理脚本，拒绝覆盖 " + str(path))


def install_menu(src):
    check_menu()
    atomic(MENU, (src / "deploy/docker_manager.py").read_text(), 0o700)
    atomic(PROFILE, "# " + MARK + "\n" + (src / "deploy/az100-menu.sh").read_text(), 0o644)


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
        cli(image, "bootstrap-admin")
        panel(image)
        ready()
        install_menu(src)
    except BaseException:
        current = owned(NAME, NAME)
        if current:
            docker("rm", "-f", current["Id"])
        failed = HOME.with_name(NAME + "-failed-" + secrets.token_hex(5))
        HOME.rename(failed)
        print("初始化失败，保留诊断数据：", failed)
        raise
    print("重新登录 SSH 后运行 az，当前终端可使用 /usr/local/sbin/az100")
    if sys.stdin.isatty():
        host = input("Caddy 自动 HTTPS · 输入已解析的域名，回车跳过 > ").strip()
        if host:
            try:
                configure("1", host)
            finally:
                show()
            return
    show()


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
    if mode == "3":
        require(input("确认已停用外部反代，输入 SSH 继续 > ") == "SSH", "已取消")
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
        save_config(entry, host)
        panel(image)
        ready(host)
        if mode == "1":
            docker("run", "-d", "--name", PROXY, "--label", LABEL + "=" + PROXY,
                   "--network", "host", "--restart", "unless-stopped", "-v", bind,
                   "-v", str(HOME / "certs") + ":/data:z", "-v", str(HOME / "config") + ":/config:z",
                   CADDY, capture=True)
            print("正在验证证书和 HTTPS 入口，请稍候…")
            ready(host, True)
    except BaseException:
        print("配置未完成，正在恢复此前的访问方式。")
        atomic(ENV, old)
        restore(NAME, prior)
        restore(PROXY, prior_proxy)
        raise
    docker("rm", prior)
    if prior_proxy:
        docker("rm", prior_proxy)


def upgrade(src, rev, legacy=False):
    check_menu()
    old = owned(NAME, NAME, legacy=legacy)
    require(old and not inspect(NAME + "-previous"), "未找到可升级实例或上次升级未完成")
    settings = config()
    image = build(src, rev)
    snapshot = HOME / "backups" / (time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3))
    snapshot.mkdir(parents=True, mode=0o700)
    docker("stop", "-t", TIMEOUT, old["Id"])
    try:
        shutil.copytree(STATE, snapshot / "state", symlinks=True)
        shutil.copy2(ENV, snapshot / "panel.env")
        atomic(snapshot / "image", old["Image"] + "\n")
        docker("rename", old["Id"], NAME + "-previous")
    except BaseException:
        docker("start", old["Id"])
        raise
    try:
        panel(image)
        ready(settings.get("AZURE_MANAGER_ORIGIN", "").split("https://")[-1])
        install_menu(src)
    except BaseException:
        print("升级失败，恢复原数据和容器。")
        new = owned(NAME, NAME)
        if new:
            docker("rm", "-f", new["Id"])
        STATE.rename(snapshot / "failed-state")
        (snapshot / "state").rename(STATE)
        docker("rename", old["Id"], NAME)
        docker("start", old["Id"])
        raise
    docker("rm", old["Id"])
    print("升级完成，升级前备份：", snapshot)


def update():
    rev = input("输入 shinkumiyo/azure-100-console 的 40 位提交号 > ").strip()
    require(re.fullmatch("[a-f0-9]{40}", rev), "无效提交号")
    with tempfile.TemporaryDirectory() as d:
        src = Path(d)
        run("git", "init", "-q", src)
        run("git", "-C", src, "fetch", "--depth", "1", REPO, rev)
        require(run("git", "-C", src, "rev-parse", "FETCH_HEAD", capture=True).strip() == rev,
                "提交号不匹配")
        run("git", "-C", src, "checkout", "-q", "--detach", rev)
        require((src / "deploy/docker_manager.py").is_file(), "此版本不支持 Docker 管理")
        upgrade(src, rev)


def uninstall():
    check_menu()
    config()
    require(not any(inspect(role + "-previous") for role in (NAME, PROXY)), "存在未完成的操作")
    targets = [owned(role, role) for role in (PROXY, NAME)]
    require(HOME.resolve() == HOME and not any(os.path.ismount(p) for p in [HOME, *HOME.rglob("*")]),
            "数据目录含独立挂载点，请先处理")
    print("永久删除面板、专用 Caddy、证书、数据库、密钥及本地备份。保留 Docker 引擎及云资源。")
    if input("输入 UNINSTALL 确认 > ") != "UNINSTALL":
        return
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
    PROFILE.unlink(missing_ok=True)
    MENU.unlink(missing_ok=True)
    print("卸载完成，重新登录以清除 az 快捷命令。")


def menu(args):
    if not args:
        print("""
  Azure 100 Console Docker
  1  安装面板           2  备份并升级
  3  查看安全入口       4  重置管理员密码
  5  Caddy 自动 HTTPS   6  状态与解锁 IP
  7  重启面板           8  完整卸载
  0  退出""")
    choice = args[0] if args else input("请选择 [0-8] > ").strip()
    if choice == "0":
        return
    if choice == "1":
        require(not HOME.exists(), "已安装，请选择 2 升级。")
        raise RuntimeError("请从项目目录运行 sh setup.sh docker")
    if choice == "3":
        show(local=True)
        return
    if choice == "8":
        uninstall()
        return
    obj = owned(NAME, NAME)
    require(obj, "未找到面板容器")
    if choice == "2":
        update()
    elif choice == "4":
        if input("清除登录限制、会话和验证方式，输入 RESET 继续 > ") == "RESET":
            docker("stop", "-t", TIMEOUT, obj["Id"])
            try:
                cli(obj["Image"], "bootstrap-admin", "--recover")
            finally:
                docker("start", obj["Id"])
    elif choice == "5":
        print("更换域名前请先解绑 Passkey。请保证域名已解析并开放 TCP 80、443。")
        mode = input("1 自动 Caddy  2 已有反代  3 恢复 SSH 隧道  0 返回 [1] > ") or "1"
        if mode != "0":
            configure(mode, "" if mode == "3" else input("域名 > "))
            show()
    elif choice == "6":
        print("面板", obj["State"]["Status"])
        proxy = owned(PROXY, PROXY)
        print("Caddy", proxy["State"]["Status"] if proxy else "未配置")
        address = (args[1] if len(args) > 1 else "") if args else input("输入 IP 解锁，回车跳过 > ")
        if address:
            docker("exec", obj["Id"], "flask", "--app", "app", "unlock-ip", "--",
                   str(ipaddress.ip_address(address.strip())))
    elif choice == "7":
        if input("确认已等待任务结束，重启面板？[y/N] ").lower() == "y":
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
    with open("/run/az100-docker.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args[:1] == ["install"]:
            src = Path(__file__).resolve().parents[1]
            if HOME.exists():
                require(not MENU.exists() and owned(NAME, NAME, legacy=True),
                        "已有部署，请从 az 菜单升级")
                require(input("将备份并接管旧版面板容器，输入 UPGRADE 继续 > ") == "UPGRADE", "已取消")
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
