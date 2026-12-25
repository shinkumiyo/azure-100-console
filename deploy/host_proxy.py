"""Detect the host listener before choosing a proxy for either installation."""
import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


NGINX = Path("/usr/sbin/nginx")
SITES = Path("/etc/nginx/conf.d")
SITE = SITES / "azure-100-console.conf"
WEBROOT = Path("/var/www/azure-100-console-acme")
LIVE = Path("/etc/letsencrypt/live")
NAMES = {"nginx": "Nginx", "openresty": "OpenResty", "apache2": "Apache",
         "httpd": "Apache", "haproxy": "HAProxy", "traefik": "Traefik",
         "docker-proxy": "Docker", "caddy": "Caddy", "envoy": "Envoy"}


def detect(output, system_caddy, external_caddy):
    try:
        busy = subprocess.run(["ss", "-Hlntp", "( sport = :80 or sport = :443 )"],
                              capture_output=True, text=True, timeout=6, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "manual", "无法检查监听端口，请安装 ss（iproute2）", None
    names = set(re.findall(r'\("([^"]+)",pid=', busy))
    if busy and (len(names) != 1 or any('",pid=' not in line for line in busy.splitlines())):
        return "manual", "多个服务或未识别的进程占用 80 / 443", None
    if names == {"nginx"}:
        pid = output("systemctl", "show", "nginx.service", "-p", "MainPID", "--value")
        if (pid.isdigit() and pid in re.findall(r'"nginx",pid=(\d+)', busy)
                and Path("/proc", pid, "exe").resolve() == NGINX
                and output("systemctl", "is-active", "nginx.service") == "active"):
            return "nginx", "系统 Nginx", None
        return "manual", "自定义 Nginx 或 OpenResty", None
    if names and names != {"caddy"}:
        return "manual", NAMES.get(next(iter(names)), "其他代理"), None
    if system_caddy():
        return "system", "系统 Caddy", None
    if busy:
        shared = external_caddy(busy)
        if shared and shared["supported"]:
            return "shared", "已有 Caddy", shared
        if shared:
            return "manual", "自定义 Caddy", None
        if (output("systemctl", "is-active", "azure-manager-caddy.service") == "active"
                or output("docker", "inspect", "-f", "{{.State.Running}}", "azure-100-console-caddy") == "true"):
            return "owned", "面板专用 Caddy", None
        return "manual", "未确认归属的 Caddy", None
    # Published container ports may be implemented entirely by firewall rules.
    if Path("/var/run/docker.sock").exists():
        published = output("docker", "ps", "--format", "{{.Ports}}")
        if re.search(r":(?:80|443)->", published):
            return "manual", "Docker 已发布 80 / 443", None
    for exe in ("nginx", "openresty", "apache2", "httpd", "traefik", "haproxy", "caddy", "envoy"):
        if shutil.which(exe):
            return "manual", NAMES[exe] + " 已安装但未监听 80 / 443", None
    return "new", "未检测到反向代理，80 / 443 空闲", None


def run(*cmd, timeout=30):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} 执行失败，请检查服务状态、域名解析和证书。")
    return result.stdout


def check_paths():
    for item in (SITES, SITES.parent, NGINX):
        if item.resolve() != item or not item.exists() or item.stat().st_uid or item.stat().st_mode & 0o022:
            raise RuntimeError("Nginx 路径非标准或权限不安全，请选 2 接入。")


def site_text():
    if SITE.is_symlink() or (SITE.exists() and (not SITE.is_file() or SITE.stat().st_uid)):
        raise RuntimeError("Nginx 站点文件归属异常，未修改。")
    return SITE.read_bytes() if SITE.exists() else None


def save_site(expected, data):
    if site_text() != expected:
        raise RuntimeError("Nginx 站点已被其他工具修改，未覆盖。")
    if data is None:
        SITE.unlink(missing_ok=True)
    else:
        with tempfile.NamedTemporaryFile(dir=SITES, prefix=".az100-", delete=False) as stream:
            stream.write(data)
        try:
            if expected is None:
                os.link(stream.name, SITE)
            else:
                os.replace(stream.name, SITE)
        finally:
            Path(stream.name).unlink(missing_ok=True)


def reload_nginx():
    result = subprocess.run([NGINX, "-t"], capture_output=True)
    if result.returncode or b"conflicting server name" in result.stderr:
        raise RuntimeError("Nginx 配置检查失败或域名重复，未加载新站点。")
    run("systemctl", "reload", "nginx.service")


def existing_domain(dump, host):
    text = re.sub(r"(?m)#.*$", "", dump)
    for directive in re.findall(r"\bserver_name\s+([^;]+);", text):
        for name in directive.lower().split():
            name = name.strip("'\"")
            if name == host or name.startswith(("~", "$")):
                return True
            if name.startswith(("*.", ".")) and ("." + host).endswith(name.lstrip("*")):
                return True
            if name.endswith(".*") and host.startswith(name[:-1]):
                return True
    return False


def server(host, ipv6, cert=None):
    def listen(port):
        suffix = " ssl" if port == 443 else ""
        return f"listen {port}{suffix};" + (f"\n    listen [::]:{port}{suffix};" if ipv6 else "")
    redirect = "return 404;" if not cert else f"return 301 https://{host}$request_uri;"
    text = f"""# Managed by Azure 100 Console
server {{
    {listen(80)}
    server_name {host};
    access_log off;
    location ^~ /.well-known/acme-challenge/ {{ root {WEBROOT}; }}
    location / {{ {redirect} }}
}}
"""
    if cert:
        location = Path(__file__).with_name("nginx-location.conf").read_text()
        text += f"""server {{
    {listen(443)}
    server_name {host};
    ssl_certificate {cert}/fullchain.pem;
    ssl_certificate_key {cert}/privkey.pem;
    access_log off;
{location}
}}
"""
    return text.encode()


def certbot_ready():
    if not shutil.which("certbot"):
        if not shutil.which("apt-get"):
            raise RuntimeError("请先安装系统 Certbot 或选择 2 使用已有证书。")
        run("apt-get", "update", timeout=180)
        run("apt-get", "install", "-y", "--no-remove", "certbot", timeout=300)
    for timer in ("certbot.timer", "certbot-renew.timer", "snap.certbot.renew.timer"):
        if subprocess.run(["systemctl", "is-active", "--quiet", timer]).returncode == 0:
            return
    raise RuntimeError("尚未启用 Certbot 自动续期定时器，请配置后再试。")


def issue(host):
    if WEBROOT.is_symlink() or WEBROOT.resolve() != WEBROOT:
        raise RuntimeError("证书验证目录不安全，已停止。")
    WEBROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    if WEBROOT.stat().st_uid or WEBROOT.stat().st_mode & 0o022:
        raise RuntimeError("证书验证目录权限异常。")
    WEBROOT.chmod(0o755)
    print("正在通过 Nginx 验证域名并申请证书…", flush=True)
    run("certbot", "certonly", "--non-interactive", "--agree-tos", "--register-unsafely-without-email",
        "--webroot", "-w", str(WEBROOT), "--cert-name", "az100-" + host, "-d", host,
        "--deploy-hook", "/usr/sbin/nginx -t && systemctl reload nginx.service", timeout=210)


@contextlib.contextmanager
def nginx_site(mode, host, root):
    check_paths()
    marker = root / "managed-nginx"
    old = marker.read_bytes() if marker.exists() else None
    if site_text() != old:
        raise RuntimeError("面板 Nginx 站点已被其他工具修改，未覆盖。")
    dump = run(NGINX, "-T")
    if "# configuration file /etc/nginx/nginx.conf:" not in dump:
        raise RuntimeError("无法确认系统 Nginx 的主配置路径，请选 2 接入。")
    if not re.search(r"(?m)^\s*include\s+/etc/nginx/conf\.d/\*\.conf\s*;", dump):
        raise RuntimeError("Nginx 未加载标准 conf.d 目录，请在原管理工具中添加反代后选 2。")
    active = old
    try:
        new = None
        if mode == "1":
            if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})", host):
                raise ValueError("请输入完整域名。")
            if existing_domain(dump.replace(old.decode(), "", 1) if old else dump, host):
                raise RuntimeError("Nginx 已有同名或通配符站点。已做好反代请选 2，否则请换一个域名。")
            ipv6 = bool(re.search(r"(?m)^\s*listen\s+\[::\]:(80|443)\b", dump))
            cert = LIVE / ("az100-" + host)
            if not (cert / "fullchain.pem").is_file():
                if (LIVE / host / "fullchain.pem").is_file():
                    cert = LIVE / host
                    print("复用已有证书。续期仍由原证书管理工具负责。")
                else:
                    print("将使用 Certbot 和 Let's Encrypt 申请证书并自动续期。缺少 Certbot 时将通过 APT 安装。")
                    print("请确认域名已解析、80 / 443 可访问。服务条款 https://letsencrypt.org/repository/")
                    if input("同意服务条款并申请证书？[y/N] › ").strip().lower() != "y":
                        raise RuntimeError("已取消申请。")
                    certbot_ready()
                    challenge = (old or b"") + server(host, ipv6)
                    save_site(active, challenge)
                    active = challenge
                    reload_nginx()
                    issue(host)
            if not (cert / "privkey.pem").is_file():
                raise RuntimeError("未找到完整的证书和密钥。")
            new = server(host, ipv6, cert)
        if active != new:
            save_site(active, new)
            active = new
            reload_nginx()
        yield "2" if mode == "1" else mode
        if new:
            marker.write_bytes(new)
        else:
            marker.unlink(missing_ok=True)
    except BaseException:
        if active != old:
            save_site(active, old)
            reload_nginx()
        raise
