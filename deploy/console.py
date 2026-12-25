"""Shared host-side menu and Caddy integration. Invoked with isolated Python."""
import contextlib
import ipaddress
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata

MENU = "/usr/local/sbin/az100"
CADDY = Path("/etc/caddy/Caddyfile")
START = "# BEGIN Azure 100 Console managed site\n"
END = "# END Azure 100 Console managed site\n"


def read(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)


def output(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=5, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def public_ip():
    ssh = os.getenv("SSH_CONNECTION", "").split()
    candidates = ssh[2:3] + re.findall(r"inet ([\d.]+)/", output("ip", "-o", "-4", "addr", "show", "scope", "global"))
    for value in candidates:
        try:
            ip = ipaddress.IPv4Address(value)
            if ip.is_global and not ip.is_multicast:
                return str(ip)
        except ValueError:
            continue
    return ""


def show(path):
    cfg = read(path)
    base = cfg.get("AZURE_MANAGER_ORIGIN")
    if not base:
        if cfg.get("AZURE_MANAGER_BIND") != "0.0.0.0:7777":
            print("仅限本机监听（127.0.0.1:7777）。请先选 4 配置 HTTPS（或 4 → 3 开启公网 HTTP），再按 3 查看可访问的安全入口。")
            if sys.stdin.isatty():
                return
            base = "http://127.0.0.1:7777"
        else:
            print("高风险 · HTTP 会明文传输密码和会话。请限制 7777 来源并尽快配置 HTTPS。")
            ip = public_ip()
            if not ip and sys.stdin.isatty():
                ip = input("未识别到公网 IPv4，请输入 VPS 公网 IP（回车跳过） > ").strip()
            if not ip:
                print("未检测到公网 IP。请核对 VPS 网络和端口映射。")
                return
            base = "http://" + str(ipaddress.IPv4Address(ip)) + ":7777"
    link = base + "/" + cfg["AZURE_MANAGER_ENTRY"]
    print("  " + paint("1", "安全入口") + "  请在浏览器打开完整链接")
    print("  " + paint("1;4;36", link))


def login_summary(path, credentials, deployment):
    """Render only at the destination terminal, after startup and access setup."""
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    title = deployment + " 部署完成" if deployment else "管理员密码已重置"
    print("\n  " + paint("1;36", "Azure 100 Console") + "  " + paint("1;32", "✓ " + title))
    rule()
    try:
        show(path)
    except (OSError, ValueError, EOFError, KeyError):
        print("  未能显示入口，请在管理菜单选择 3 查看。", file=sys.stderr)
    print("\n  " + paint("1;33", "临时密码仅显示一次") + "  请保存登录信息，勿分享截图")
    if not interactive:
        print("  管理菜单  az  ·  备用命令 " + MENU)
        print(credentials.rstrip(), flush=True)
        return
    for line in credentials.rstrip().splitlines():
        label, _, value = line.partition("：")
        if label in ("管理员", "临时密码") and value:
            secret = label == "临时密码"
            gap = " " * (10 - cells(label))
            if columns() < 10 + cells(value):
                gap = "\n  "
            print("  " + paint("1", label) + gap + paint("1;30;103" if secret else "1;36", value))
        else:
            print("\n  " + line)
    rule()
    print("  管理菜单  " + paint("1;36", "az") + "  ·  已有 Azure CLI 时用 " + MENU)
    if deployment:
        try:
            input("\n  请先保存上方信息，按回车退出安装 › ")
        except (EOFError, KeyboardInterrupt):
            print()


def system_caddy():
    if CADDY.is_file() and output("systemctl", "is-active", "caddy.service") == "active":
        cmd = output("systemctl", "show", "caddy.service", "-p", "ExecStart", "--value")
        if re.search(r"--config(?:=| )/etc/caddy/Caddyfile(?:\s|;|$)", cmd) and "--resume" not in cmd:
            return True
    return False


def external_caddy(busy):
    """Detect a non-standard running Caddy binary and --config path from ss output."""
    if not busy:
        return None
    pids = re.findall(r'"caddy",pid=(\d+)', busy)
    for pid in dict.fromkeys(pids):
        try:
            parts = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "ignore").split("\x00")
        except OSError:
            continue
        binary = parts[0] if parts else ""
        cfg = ""
        for idx, arg in enumerate(parts):
            if arg == "--config" and idx + 1 < len(parts):
                cfg = parts[idx + 1]
                break
            if arg.startswith("--config="):
                cfg = arg.split("=", 1)[1]
                break
        if cfg == "/opt/azure-manager/caddy/Caddyfile":
            continue  # Our own dedicated proxy is replaced by caddy_manager.
        if cfg == "/etc/caddy/Caddyfile" and Path("/var/lib/azure-100-console/panel.env").is_file():
            own = output("docker", "inspect", "-f", '{{.State.Pid}} {{index .Config.Labels "io.az100.managed"}}',
                         "azure-100-console-caddy")
            if own == pid + " azure-100-console-caddy":
                continue
        if binary or cfg:
            supported = (bool(cfg) and "run" in parts and "--resume" not in parts
                         and len(set(pids)) == 1 and not re.search(r"[\x00-\x1f\x7f]", cfg))
            return {"pid": pid, "config": cfg if supported else "配置路径未确认", "supported": supported}
    return None


def proxy_helper():
    return runpy.run_path(str(Path(__file__).with_name("host_proxy.py")))


def proxy_plan():
    return proxy_helper()["detect"](output, system_caddy, external_caddy)


def access(first=False):
    if first and not sys.stdin.isatty():
        return None
    if first:
        import termios
        termios.tcflush(0, termios.TCIFLUSH)
    kind, name, ext_caddy = proxy_plan()
    print("  检测结果  " + name)
    if ext_caddy:
        print("  配置文件  " + ext_caddy["config"])
    if kind == "manual":
        print("  不安装其他代理。请用原管理工具配置证书和反代，转发至 http://127.0.0.1:7777。")
    print("\n  " + paint("1;36", "配置访问方式"))
    rule()
    if kind != "manual":
        label = {"nginx": "复用 Nginx · 现有证书或 Certbot",
                 "new": "安装面板专用 Caddy · 自动 HTTPS",
                 "owned": "配置面板专用 Caddy"}.get(kind, "复用现有 Caddy · 自动 HTTPS")
        print("  " + paint("1;36", "[1]") + "  " + label)
    print("  " + paint("1;36", "[2]") + "  接入已有 HTTPS 反向代理")
    print("  " + paint("1;31", "[3]") + "  公网 HTTP · 7777（明文）")
    print("  [0]  " + ("暂不开放，仅限本机（默认）" if first else "返回上一级"))
    rule()
    choice = input("  选择 › ").strip() or "0"
    if choice == "0" or (first and not choice):
        return None
    if choice == "3":
        print("将停用面板 HTTPS 并监听所有 IPv4 接口。密码、订阅凭据和会话可能被截获。")
        print("请先解绑 Passkey，移除手动反代，并在防火墙中将 TCP 7777 限制为自己的 IP。")
        if input("确认启用公网 HTTP？[y/N] > ").strip().lower() == "y":
            return ("3", "")
        return False
    if choice not in ("1", "2"):
        raise ValueError("请选择 0 到 3")
    if kind == "manual" and choice == "1":
        print("未安装新代理。请先配置现有反代，完成后选 2。")
        return None
    if choice == "2":
        print("更换域名前请先解绑 Passkey。请确认域名已解析到本机，并由现有反向代理监听 80 / 443。")
        if ext_caddy:
            print("请用原管理工具添加以下站点并重载，完成后再输入域名。")
            print("  <你的域名> {\n      reverse_proxy 127.0.0.1:7777 {\n          header_up -X-Forwarded-Ssl\n          header_up -X-Forwarded-Protocol\n          header_up -X-Real-IP\n      }\n  }")
        else:
            print("请先在本机代理配置 HTTPS → http://127.0.0.1:7777，保留 Host 并覆盖 X-Forwarded-Proto 和 X-Forwarded-For。")
    elif kind == "nginx":
        print("请输入已解析到本机的新域名。已配置反代的域名请选 2。")
    elif kind in ("shared", "system"):
        print("输入一个已解析到本机的新域名。将自动备份、添加独立站点并验证 HTTPS。")
    else:
        print("更换域名前请先解绑 Passkey。请确保域名已解析，TCP 80、443 可用。")
    host = input("  面板域名（0 返回） > ").strip()
    if choice == "1":
        choice = "auto:" + kind
    return (choice, host) if host not in ("", "0") else False


def access_menu(first, path, apply):
    interactive = sys.stdin.isatty() and not first
    while True:
        try:
            choice = access(first)
            if choice is None:
                return
            if choice is False:
                if sys.stdin.isatty():
                    print("已返回上一级。")
                    continue
                print("已取消，访问方式未更改。")
                return
            apply(*choice)
            if not first:
                print("\n  " + paint("1;32", "✓ HTTPS 已就绪" if choice[1] else "已启用公网 HTTP"))
                show(path)
                if interactive:
                    subprocess.run([MENU, "login-info", "--offer"], check=True)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            if not interactive:
                raise
            print("配置未完成。", exc)
            if isinstance(exc, ValueError):
                continue
            print("已返回主菜单。选 3 查看当前入口，选 4 重新配置。")
            return
        else:
            return


def put(data, expected, path):
    st = path.stat()
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        new = Path(temp) / "Caddyfile"
        new.write_bytes(data)
        os.chown(new, st.st_uid, st.st_gid)
        os.chmod(new, st.st_mode & 0o777)
        if path.is_symlink() or path.read_bytes() != expected:
            raise RuntimeError("Caddy 配置已被其他进程修改，已停止。")
        os.replace(new, path)


@contextlib.contextmanager
def site(mode, host, template, root):
    """Use one reversible site block for system and custom host installations."""
    marker = root / "managed-site"
    record = root / "managed-caddy-path"
    nginx = (root / "managed-nginx").exists()
    if mode != "1" and not mode.startswith("auto:") and not marker.exists() and not nginx:
        yield mode
        return
    kind, label, external = proxy_plan()
    if mode.startswith("auto:"):
        if mode != "auto:" + kind:
            raise RuntimeError("代理服务发生变化，请重新选择访问方式。")
        mode = "1"
    if kind == "manual":
        raise RuntimeError(label + "，未安装或修改代理。请用原管理工具配置后选 2。")
    if (nginx and kind != "nginx") or (marker.exists() and kind not in ("shared", "system")):
        raise RuntimeError("原反代未运行或已发生变化，未修改任何站点。")
    if kind == "nginx":
        with proxy_helper()["nginx_site"](mode, host, root) as result:
            yield result
        return
    standard = kind == "system"
    shared = None
    if external:
        shared = runpy.run_path(str(Path(__file__).with_name("shared_caddy.py")))["SharedCaddy"](external)
    if not standard and not shared:
        if marker.exists():
            raise RuntimeError("原有 Caddy 不可用，请先检查服务。")
        yield mode
        return
    attach = mode == "1"
    cfg = shared.path if shared else CADDY
    if marker.exists() and cfg != (Path(record.read_text()) if record.exists() else CADDY):
        raise RuntimeError("原有 Caddy 配置路径已变更，未修改任何站点。")
    for path in (cfg, cfg.parent):
        if path.is_symlink() or path.stat().st_uid or path.stat().st_mode & 0o022:
            raise RuntimeError("共享 Caddy 配置权限不安全，请改用手动反代。")
    before = cfg.read_bytes()
    original = before.decode()
    old = marker.read_text() if marker.exists() else ""
    if marker.exists() and (not old or original.count(old) != 1):
        raise RuntimeError("面板站点已被手动更改，请核对 Caddyfile。")
    base = original.replace(old, "", 1) if old else original
    site_pattern = re.compile(r"(?m)^\s*(?:https?://)?" + re.escape(host.lower()) + r"(?::\d+)?\s*(?:,|\{|$)")
    if START in base or END in base or (attach and site_pattern.search(base.lower())):
        raise RuntimeError("已有同名站点或管理标记，未覆盖。请核对配置或选择手动反代。")
    block = ""
    if attach:
        # Both templates begin with a dedicated global options block.
        site_text = template(host).split("}\n", 1)[1]
        if not site_text.startswith(host + " {"):
            raise ValueError("站点模板异常")
        block = "\n" + START + site_text + END
    after = (base + block).encode()
    if after == before and not shared:
        yield "2" if attach else mode
        return
    if shared:
        old_host = old[len("\n" + START):].partition(" {")[0] if old else ""
        shared.prepare(before, after, host if attach else "", old_host)
        if after == before:
            shared.reload()
            try:
                yield "2" if attach else mode
            except BaseException:
                shared.reload(rollback=True)
                raise
            return
    else:
        user = output("systemctl", "show", "caddy.service", "-p", "User", "--value")
        cmd = ["caddy", "validate", "--config", "-", "--adapter", "caddyfile"]
        if user and user != "root":
            cmd = ["runuser", "-u", user, "--"] + cmd
        result = subprocess.run(cmd, input=after, cwd=cfg.parent, capture_output=True, timeout=30)
        if result.returncode:
            raise RuntimeError("Caddy 校验失败，已保留原配置。请检查域名是否重复及导入文件权限。")
    with tempfile.NamedTemporaryFile(dir=root, prefix="Caddyfile.backup-", delete=False) as stream:
        stream.write(before)
        backup = stream.name
    print("已备份", backup)

    def reload_config(rollback=False):
        if shared:
            shared.reload(rollback)
        else:
            subprocess.run(["systemctl", "reload", "caddy.service"], check=True, timeout=45)

    def remember(text):
        if text:
            record.write_text(str(cfg))
            marker.write_text(text)
        else:
            marker.unlink(missing_ok=True)
            record.unlink(missing_ok=True)

    put(after, before, cfg)
    try:
        reload_config()
        remember(block)
        yield "2" if attach else mode
    except BaseException:
        put(before, after, cfg)
        remember(old)
        reload_config(rollback=True)
        raise


def paint(code, value):
    if not sys.stdout.isatty() or "NO_COLOR" in os.environ or os.getenv("TERM") == "dumb":
        return value
    return f"\033[{code}m{value}\033[0m"


def columns():
    return max(20, min(72, shutil.get_terminal_size().columns - 4))


def rule():
    print("  " + paint("2;36", "─" * columns()))


def cells(label):
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in label)


def action_rows(rows, danger=()):
    width = columns()
    for first, second in rows:
        def option(item):
            number, label = item
            color = "1;31" if number in danger else "1;36"
            return paint(color, f"[{number}]") + "  " + label
        if width >= 58 and cells(second[1]) + 5 <= width // 2:
            print("  " + option(first) + " " * (width // 2 - 5 - cells(first[1])) + option(second))
        else:
            print("  " + option(first))
            print("  " + option(second))


def security():
    while True:
        print("\n  " + paint("1;36", "Azure 100 Console") + "  /  安全与登录管理")
        rule()
        action_rows((
            ((1, "最近登录记录"), (2, "查看封禁 IP")),
            ((3, "解封指定 IP"), (4, "解封全部 IP")),
            ((5, "更换安全入口"), (6, "冻结云端写入")),
            ((7, "恢复标准模式"), (8, "清空 IP 白名单")),
        ), danger=(4, 6, 8))
        rule()
        print("  [0]  返回主菜单")
        print("  " + paint("2", "解封 IP 不会解除账号限制。"))
        action = input("  选择 › ").strip() or "0"
        if action == "0":
            return
        if action not in ("1", "2", "3", "4", "5", "6", "7", "8"):
            print("请输入 0 到 8。")
            continue
        if action == "3":
            address = input("IP 地址（0 返回） > ").strip()
            if address not in ("", "0"):
                try:
                    subprocess.run([MENU, "5", str(ipaddress.ip_address(address))])
                except ValueError:
                    print("请输入完整的 IPv4 或 IPv6 地址。")
        elif action in ("1", "2", "4", "5", "6", "7", "8"):
            prompt = {
                "4": "解除所有当前 IP 封禁",
                "5": "更换入口并重启面板，旧链接将失效，请先等待任务完成",
                "6": "冻结全部 Azure 资源写入（切换至只读模式）",
                "7": "恢复标准安全模式",
                "8": "清空管理员 IP 白名单",
            }
            if action in prompt and input(prompt[action] + "，确认？[y/N] > ").strip().lower() != "y":
                print("已取消。")
                continue
            subprocess.run([MENU, "security", action])


def draw_menu(docker, version, running, origin, public):
    width = columns()
    deployment = "Docker" if docker else "原生部署"
    title = "Azure 100 Console"
    print("\n  " + paint("1;36", title) +
          (" " * (width - cells(title) - cells(deployment)) if width >= 32 else "\n  ") +
          paint("1", deployment))
    rule()
    status = paint("1;32", "● 运行中") if running else paint("1;31", "○ 未运行")
    sep = "    " if width >= 38 else "\n  "
    print(f"  服务  {status}{sep}版本  {version}")
    if origin:
        host = origin.partition("://")[2] or origin
        print("  访问  " + paint("32", "HTTPS") + ("  " if cells(host) + 15 <= width else "\n  ") + host)
    elif public:
        print("  访问  " + paint("1;31", "公网 HTTP · 7777"))
        print("  " + paint("33", "明文传输，建议选 4 启用 HTTPS"))
    else:
        print("  访问  仅本机  " + paint("33", "选 4 配置域名"))
    if not running:
        print("  " + paint("33", "服务未运行，选 1 检查或选 6 重启。"))
    rule()
    print("  " + paint("1", "面板管理"))
    action_rows((
        ((1, "检查服务状态"), (2, "检查并升级面板")),
        ((3, "查看登录入口"), (4, "配置 HTTPS / 公网 HTTP")),
        ((5, "安全与登录管理"), (6, "重启面板")),
    ))
    print("\n  " + paint("1;33", "需确认") + paint("2", "   回车默认取消"))
    action_rows((((7, "重置密码并清除验证方式"), (8, "完整卸载并删除本机数据")),), danger=(7, 8))
    rule()
    print("  [0]  退出")


def dashboard(docker):
    root = Path("/var/lib/azure-100-console" if docker else "/opt/azure-manager/current")
    env = root / "panel.env" if docker else Path("/etc/azure-manager.env")
    while env.is_file() and Path(MENU).exists():
        cfg = read(env)
        state = (output("docker", "inspect", "-f", "{{.State.Status}}", "azure-100-console")
                 if docker else output("systemctl", "is-active", "azure-manager.service"))
        running = state in ("active", "running")
        origin = cfg.get("AZURE_MANAGER_ORIGIN")
        public = cfg.get("AZURE_MANAGER_BIND") == "0.0.0.0:7777"
        version = (root / "REVISION").read_text().strip()[:10] if (root / "REVISION").exists() else "本地"
        draw_menu(docker, version, running, origin, public)
        choice = input("  选择 › ").strip() or "0"
        if choice == "0":
            break
        if choice == "5":
            security()
        elif choice in list("1234678"):
            result = subprocess.run([MENU, choice])
            if result.returncode:
                print(paint("33", "  操作未完成，请查看上方提示。"))
            if result.returncode == 0 and choice == "2" and Path(MENU).exists():
                os.execv(MENU, [MENU])
            if sys.stdin.isatty() and choice in ("1", "3", "4", "7"):
                input("\n  按回车返回主菜单 › ")
        else:
            print("请输入 0 到 8。")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "show":
            show(Path(sys.argv[2]))
        elif sys.argv[1] == "login-summary":
            with os.fdopen(3, encoding="utf-8") as stream:
                login_summary(Path(sys.argv[2]), stream.read(), sys.argv[3])
        else:
            dashboard(sys.argv[1] == "docker")
    except (EOFError, KeyboardInterrupt):
        print()
