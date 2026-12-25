"""Manage only the dedicated Azure 100 Caddy instance. Run from az100 as root."""
import errno
import runpy
import secrets
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PANEL = "azure-manager.service"
UNIT = "azure-manager-caddy.service"
SERVICE = Path("/etc/systemd/system") / UNIT
ENV = Path("/etc/azure-manager.env")
ROOT = Path("/opt/azure-manager")
PROXY = ROOT / "caddy"
SERVICE_TEXT = """[Unit]
Description=Azure 100 Console Caddy HTTPS reverse proxy
After=network-online.target azure-manager.service
Wants=network-online.target

[Service]
DynamicUser=yes
StateDirectory=azure-manager-caddy
StateDirectoryMode=0700
Environment=XDG_DATA_HOME=/var/lib/azure-manager-caddy
Environment=XDG_CONFIG_HOME=/var/lib/azure-manager-caddy
ExecStart=/opt/azure-manager/caddy/caddy run --adapter caddyfile --config /opt/azure-manager/caddy/Caddyfile
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectHome=true
ProtectSystem=strict
PrivateTmp=true
UMask=0077
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def domain(value):
    name = value.strip().lower()
    if len(name) > 253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", name):
        raise ValueError("请输入完整公网域名，不含协议、端口或路径。")
    return name


def caddyfile(host):
    return """{
    admin off
}
""" + domain(host) + """ {
    reverse_proxy 127.0.0.1:7777 {
        header_up -X-Forwarded-Ssl
        header_up -X-Forwarded-Protocol
        header_up -X-Real-IP
    }
}
"""


def caddy_binary(stage):
    # Only use a system administrator's binary or the OS package manager.
    for path in (Path("/usr/bin/caddy"), Path("/usr/sbin/caddy")):
        if path.is_file() and os.access(path, os.X_OK):
            return path
    if shutil.which("apt-get"):
        run("apt-get", "update", "-q", umask=0o022)
        run("apt-get", "download", "caddy", cwd=stage)
        packages = list(stage.glob("caddy_*.deb"))
        if len(packages) != 1:
            raise RuntimeError("无法定位 Caddy 软件包")
        run("dpkg-deb", "-x", packages[0], stage / "pkg")
        return stage / "pkg/usr/bin/caddy"
    for manager, args in (("dnf", ["install", "-y"]), ("zypper", ["--non-interactive", "install"]),
                          ("pacman", ["-S", "--needed", "--noconfirm"])):
        if shutil.which(manager):
            run(manager, *args, "caddy", umask=0o022)
            for path in (Path("/usr/bin/caddy"), Path("/usr/sbin/caddy")):
                if path.is_file():
                    return path
            break
    raise RuntimeError("当前软件源没有可用的 Caddy，请使用已有反向代理。")


def check_ports():
    for port in (80, 443):
        for family, address, label in ((socket.AF_INET, "0.0.0.0", "IPv4"),
                                       (socket.AF_INET6, "::", "IPv6")):
            v6 = family == socket.AF_INET6
            if v6 and not socket.has_ipv6:
                continue
            try:
                with socket.socket(family, socket.SOCK_STREAM) as sock:
                    if v6:
                        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind((address, port))
                    sock.listen(1)
            except OSError as exc:
                if v6 and exc.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT,
                                         errno.EADDRNOTAVAIL, errno.ENOPROTOOPT):
                    continue
                if exc.errno == errno.EADDRINUSE:
                    hint = f"端口已被占用。运行 ss -lntp 'sport = :{port}' 查看监听进程，已有反代请选择 4 → 2。"
                elif exc.errno in (errno.EACCES, errno.EPERM):
                    hint = "系统拒绝绑定，请检查服务权限和安全策略。"
                else:
                    hint = "绑定失败，请检查系统网络设置。"
                raise RuntimeError(f"{label} TCP {port} {hint}") from exc


def prepare(stage, host):
    socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not SERVICE.exists():
        check_ports()
    binary = caddy_binary(stage)
    new = stage / "new"
    new.mkdir()
    new.chmod(0o755)
    shutil.copyfile(binary, new / "caddy")
    (new / "caddy").chmod(0o755)
    cfg = new / "Caddyfile"
    cfg.write_text(caddyfile(host))
    cfg.chmod(0o644)
    run(new / "caddy", "validate", "--adapter", "caddyfile", "--config", cfg,
        env=dict(os.environ, HOME=str(stage), XDG_DATA_HOME=str(stage), XDG_CONFIG_HOME=str(stage)))


def ready(host, auto):
    args = ["curl", "--noproxy", "*", "-s", "--max-time", "3", "-D", "-", "-o", "/dev/null"]
    if auto:
        args += ["--resolve", f"{host}:443:127.0.0.1", f"https://{host}/"]
    else:
        if host:
            args += ["-H", f"Host: {host}", "-H", "X-Forwarded-Proto: https"]
        args += ["http://127.0.0.1:7777/"]
    limit = time.monotonic() + (120 if auto else 25)
    while time.monotonic() < limit:
        response = subprocess.run(args, capture_output=True)
        if response.returncode == 0 and b"x-console-entry: required" in response.stdout.lower():
            return
        time.sleep(2)
    raise RuntimeError("未能验证面板入口，请检查域名解析、防火墙和服务日志。")


def replace(path, content, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(content)
        os.chmod(tmp.name, mode)
    os.replace(tmp.name, path)


def remove_service(purge=False):
    if SERVICE.exists():
        run("systemctl", "disable", "--now", UNIT)
        if purge:
            run("systemctl", "clean", "--what=state", UNIT)
            SERVICE.unlink()
            run("systemctl", "daemon-reload")


def configure(stage, mode, host):
    auto = mode == "1"
    old = ENV.read_bytes()
    previous = SERVICE.read_bytes() if SERVICE.exists() else None
    active = bool(previous and subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0)
    if auto:
        prepare(stage, host)
    settings = [line for line in old.splitlines() if not line.startswith(
        (b"AZURE_MANAGER_ORIGIN=", b"AZURE_MANAGER_BIND=", b"AZURE_MANAGER_TRUST_PROXY=", b"AZURE_MANAGER_SECURE_COOKIE="))]
    flag = b"true" if host else b"false"
    settings += [b"AZURE_MANAGER_TRUST_PROXY=" + flag, b"AZURE_MANAGER_SECURE_COOKIE=" + flag]
    if mode == "3":
        settings.append(b"AZURE_MANAGER_BIND=0.0.0.0:7777")
    if host:
        settings.append(b"AZURE_MANAGER_ORIGIN=https://" + host.encode())
    try:
        remove_service()
        replace(ENV, b"\n".join(settings) + b"\n", 0o600)
        run("systemctl", "restart", PANEL)
        ready(host, False)
        if auto:
            if PROXY.exists():
                PROXY.rename(stage / "previous")
            (stage / "new").rename(PROXY)
            replace(SERVICE, SERVICE_TEXT.encode(), 0o644)
            run("systemctl", "daemon-reload")
            run("systemctl", "enable", "--now", UNIT)
            print("已启动面板专用 Caddy。")
        if host:
            print("正在验证域名证书和 HTTPS 入口，最多等待约 2 分钟。", flush=True)
            ready(host, True)
    except BaseException:
        print("配置失败，正在恢复原入口和服务。", file=sys.stderr)
        replace(ENV, old, 0o600)
        run("systemctl", "restart", PANEL)
        if SERVICE.exists():
            subprocess.run(["systemctl", "disable", "--now", UNIT])
        if (stage / "previous").exists():
            if PROXY.exists():
                PROXY.rename(stage / "failed")
            (stage / "previous").rename(PROXY)
        if previous:
            replace(SERVICE, previous, 0o644)
        elif SERVICE.exists():
            remove_service(purge=True)
        run("systemctl", "daemon-reload")
        if active:
            run("systemctl", "enable", "--now", UNIT)
        raise


def main():
    helper = runpy.run_path(str(Path(__file__).with_name("console.py")))
    if sys.argv[1:] == ["rotate"]:
        old = ENV.read_bytes()
        data = re.sub(rb"(?m)^AZURE_MANAGER_ENTRY=.*$", b"AZURE_MANAGER_ENTRY=" + secrets.token_urlsafe(32).encode(), old)
        host = next((line.split("https://")[1] for line in old.decode().splitlines()
                     if line.startswith("AZURE_MANAGER_ORIGIN=https://")), "")
        try:
            replace(ENV, data, 0o600)
            run("systemctl", "restart", PANEL)
            ready(host, False)
        except BaseException:
            replace(ENV, old, 0o600)
            run("systemctl", "restart", PANEL)
            raise
        return
    if sys.argv[1:] == ["uninstall"]:
        with helper["site"]("remove", "", caddyfile, ROOT):
            remove_service(purge=True)
        return
    def apply(mode, value):
        host = domain(value) if value else ""
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            with helper["site"](mode, host, caddyfile, ROOT) as selected:
                configure(Path(temp), selected, host)
    helper["access_menu"](sys.argv[1:] == ["first-install"], ENV, apply)


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.default_int_handler)
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit(130)
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"未完成配置。{exc}")
