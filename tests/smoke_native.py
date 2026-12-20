"""Use only on a clean, disposable Ubuntu GitHub Actions runner."""
import os
from pathlib import Path
import subprocess
from live_panel import verify, capture

root = Path("/opt/azure-manager")
menu = Path("/usr/local/sbin/az100")
env = Path("/etc/azure-manager.env")
data = Path("/var/lib/azure-manager")


def check():
    assert os.geteuid() == 0 and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    assert not any(p.exists() for p in (root, menu, env, data, Path("/var/backups/azure-manager")))
    # The checkout belongs to the unprivileged runner.
    os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory",
                      GIT_CONFIG_VALUE_0=str(Path.cwd()))
    output = capture("bash", "install.sh", "1")
    entry = next(x.split("=", 1)[1] for x in env.read_text().splitlines()
                 if x.startswith("AZURE_MANAGER_ENTRY="))
    assert entry in capture(menu, "3")
    assert "安全与登录管理" in capture(menu, answer="3\n6\n1\n2\n0\n0\n")
    login = verify(output, entry)
    capture(menu, "6", "192.0.2.10")
    capture(menu, "7", answer="Y\n")
    capture("bash", "install.sh", "2")
    assert not Path("/var/backups/azure-manager").exists()
    verify("", entry, login)
    capture(menu, "8", answer="\n")
    assert menu.exists()
    reset = capture(menu, "4", answer="Y\n")
    verify(reset, entry)
    capture(menu, "8", answer="Y\n")
    assert not any(p.exists() for p in (root, menu, env, data))
    print("PASS native install, upgrade, restart, reset, cancel and uninstall")


if __name__ == "__main__":
    try:
        check()
    except subprocess.CalledProcessError as exc:
        # Omit stdout (bootstrap secrets) and private URLs.
        print("Failed command", exc.cmd[:3], "status", exc.returncode)
        for line in exc.stderr.splitlines()[-10:]:
            if not any(key in line for key in ("http", "ENTRY", "password", "密码", "管理员")):
                print(line[:160])
        raise
