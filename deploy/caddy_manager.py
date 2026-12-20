"""Manage only the dedicated Azure 100 Caddy instance. Run from az100 as root."""
import errno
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
                    hint = f"端口已被占用。运行 ss -lntp 'sport = :{port}' 查看监听进程，已有反代请选择 5 → 2。"
                elif exc.errno in (errno.EACCES, errno.EPERM):
                    hint = "系统拒绝绑定，请检查服务权限和安全策略。"
                else:
                    hint = "绑定失败，请检查系统网络设置。"
                raise RuntimeError(f"{label} TCP {port} {hint} ({exc})") from exc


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
        (b"AZURE_MANAGER_ORIGIN=", b"AZURE_MANAGER_TRUST_PROXY=", b"AZURE_MANAGER_SECURE_COOKIE="))]
    flag = b"true" if host else b"false"
    settings += [b"AZURE_MANAGER_TRUST_PROXY=" + flag, b"AZURE_MANAGER_SECURE_COOKIE=" + flag]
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
            print("Caddy 正在申请证书并验证 HTTPS，最多等待约 2 分钟。", flush=True)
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
    if sys.argv[1:] == ["first-install"]:
        print("Caddy 自动 HTTPS 反向代理 · 请先将域名解析到本机并放行 TCP 80 和 443。")
        value = input("面板域名（如 panel.example.org，直接回车稍后配置） > ").strip()
        if value:
            host = domain(value)
            with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                configure(Path(temp), "1", host)
        return
    if sys.argv[1:] == ["uninstall"]:
        remove_service(purge=True)
        return
    print("1  Caddy 自动 HTTPS 反向代理（自动申请与续签证书）\n2  已有反向代理（手动配置）\n3  停用面板 Caddy，恢复 SSH 隧道\n0  返回")
    mode = input("请选择 [1] > ").strip() or "1"
    if mode == "0":
        return
    if mode not in ("1", "2", "3"):
        raise ValueError("无效选项")
    print("更换域名前请先解绑 Passkey。")
    if mode == "1":
        print("请将公网域名解析到本机并放行 TCP 80 和 443。已有网站占用端口时请使用选项 2。")
    if mode == "3" and input("请先停用外部反代。输入 SSH 确认 > ") != "SSH":
        return
    host = "" if mode == "3" else domain(input("域名（如 panel.example.org） > "))
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        configure(Path(temp), mode, host)


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.default_int_handler)
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError, EOFError, KeyboardInterrupt) as exc:
        sys.exit(f"未完成配置。{exc}")
