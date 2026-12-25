"""One release selector for the native and Docker menus. Private repositories require Git read access."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO = "https://github.com/shinkumiyo/azure-100-console.git"


def git(src, *args):
    return subprocess.run(
        ["git", "-C", str(src), *args], check=True, text=True, stdout=subprocess.PIPE,
        timeout=120, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
    ).stdout.strip()


def pin(script):
    rev = re.search(r"^rev=([a-f0-9]{40})$", script, re.M)
    checksum = re.search(r"^checksum=([a-f0-9]{64})$", script, re.M)
    if not rev or not checksum:
        raise RuntimeError("发布信息不完整，已取消升级。")
    return rev[1], checksum[1]


def _paint(code, text):
    if not sys.stdout.isatty() or "NO_COLOR" in os.environ or os.getenv("TERM") == "dumb":
        return text
    return f"\033[{code}m{text}\033[0m"


def _bar(step, total):
    filled = int(12 * step / total)
    pct = int(100 * step / total)
    return _paint("36", "━" * filled) + _paint("2", "─" * (12 - filled)) + f" {pct:>3d}%"


def select(src, current):
    print("  " + _bar(1, 3) + "  正在检查 Azure 100 Console 最新发布版本…", flush=True)
    git(src, "init", "-q")
    git(src, "fetch", "-q", "--depth=2", REPO, "refs/heads/main")
    rev, checksum = pin(git(src, "show", "FETCH_HEAD:setup.sh"))
    if current == rev:
        print("  " + _paint("1;32", "已是最新版本 ") + rev[:10])
        return None
    print("  " + _bar(2, 3) + "  正在下载并校验安装脚本…", flush=True)
    if rev not in git(src, "rev-list", "--max-count=2", "FETCH_HEAD").splitlines():
        git(src, "fetch", "-q", "--depth=1", REPO, rev)
    git(src, "checkout", "-q", "--detach", rev)
    if git(src, "rev-parse", "HEAD") != rev or hashlib.sha256(
            (src / "install.sh").read_bytes()).hexdigest() != checksum:
        raise RuntimeError("版本校验失败，已取消升级。")
    summary = git(src, "log", "-1", "--format=%cs  %s")
    print("  " + _bar(3, 3) + "  " + _paint("1;32", "校验通过"))
    print()
    print("  " + _paint("2;36", "╭──────────────────────────────────────────────────────╮"))
    print("    " + _paint("1;36", "升级面板") + "  ·  安装脚本 SHA-256 校验通过")
    print("  " + _paint("2;36", "├──────────────────────────────────────────────────────┤"))
    print("  当前版本   " + (current[:10] or "未知"))
    print("  目标版本   " + _paint("1;32", rev[:10]))
    print("  发布摘要   " + "".join(c for c in summary if c.isprintable())[:180])
    print("  " + _paint("2;36", "├──────────────────────────────────────────────────────┤"))
    print("  提示   升级会自动拦截运行中任务，并在停服后拍数据库快照。")
    print("         如需异地备份，请先在网页「系统设置」下载加密备份。")
    print("  " + _paint("2;36", "╰──────────────────────────────────────────────────────╯"))
    return rev if input("\n  " + _paint("1;36", "[1]") + " 开始升级    [0] 返回（默认） › ").strip() == "1" else None


def update(directory, apply):
    record = directory / "REVISION"
    current = record.read_text().strip() if record.exists() else ""
    with tempfile.TemporaryDirectory(prefix="az100-release-") as folder:
        src = Path(folder)
        try:
            rev = select(src, current)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("未能下载或校验版本，当前面板未更改。请检查服务器到 GitHub 的网络连接后重试。") from exc
        if rev:
            apply(src, rev)


if __name__ == "__main__":
    try:
        update(Path(__file__).resolve().parent,
               lambda src, rev: subprocess.run(["bash", str(src / "install.sh"), "2"], check=True))
    except (EOFError, KeyboardInterrupt):
        sys.exit("已取消。")
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
