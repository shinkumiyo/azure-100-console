"""Destructive integration test. Run only on a disposable GitHub-hosted runner."""
import os
import tempfile
from shared_caddy_live import exercise
from live_panel import verify, verify_install_summary, capture
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy import docker_manager as dm


def check():
    assert os.geteuid() == 0
    assert os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    assert not dm.HOME.exists() and not dm.MENU.exists() and not dm.PROFILE.exists()
    assert not dm.inspect(dm.NAME) and not dm.inspect(dm.PROXY)
    rev = os.environ["GITHUB_SHA"]
    # Only disposable containers. Never send a private URL or temporary login to CI logs.
    output = capture(sys.executable, "-I", "deploy/docker_manager.py", "install", rev)
    print("PASS checked-out installer, image build, bootstrap, private entry")
    entry = dm.config()["AZURE_MANAGER_ENTRY"]
    verify_install_summary(output, entry)
    verify(output, entry)
    subprocess.run([dm.MENU, "5", "192.0.2.10"], check=True)
    reset = capture(dm.MENU, "7", answer="Y\n")
    dm.ready()
    login = verify(reset, entry)
    with patch("builtins.input", return_value="y"):
        dm.menu(["6"])
    capture("sh", "setup.sh", "local", "upgrade")
    assert dm.config()["AZURE_MANAGER_ENTRY"] == entry
    verify("", entry, login)
    print("PASS restart, IP unlock, upgrade")
    # Don't request an ACME certificate or advertise a public domain from CI.
    dm.configure("3", "")
    assert dm.config()["AZURE_MANAGER_BIND"] == "0.0.0.0:7777"
    # Exercise the real TLS path without requesting a public certificate.
    cfg = dm.caddyfile("panel.example.test").replace("    reverse_proxy", "    tls internal\n    reverse_proxy")
    ca = dm.HOME / "certs/caddy/pki/authorities/local/root.crt"
    with patch.object(dm, "caddyfile", return_value=cfg), patch.dict(os.environ, CURL_CA_BUNDLE=str(ca)):
        try:
            busy = subprocess.run(["ss", "-Hlntp", "( sport = :80 or sport = :443 )"],
                                  text=True, capture_output=True).stdout.strip()
            if busy:
                print("Pre-existing 80/443 listeners:", busy)
            dm.configure("1", "panel.example.test")
        except BaseException:
            print("CA exists:", ca.is_file())
            subprocess.run(["docker", "logs", "--tail", "30", dm.PROXY], check=False)
            raise
    assert "AZURE_MANAGER_BIND" not in dm.config()
    assert dm.owned(dm.PROXY, dm.PROXY)["State"]["Running"]
    assert dm.config()["AZURE_MANAGER_ENTRY"] == entry
    print("PASS actual Caddy container, local TLS, HTTPS and public HTTP bindings")
    assert "安全与登录管理" in capture(dm.MENU, answer="5\n1\n2\n0\n0\n")
    capture(dm.MENU, "8", answer="\n")
    assert dm.owned(dm.NAME, dm.NAME)["State"]["Running"]
    with tempfile.TemporaryDirectory() as tmp:
        binary = Path(tmp) / "caddy"
        capture("docker", "cp", dm.PROXY + ":/usr/bin/caddy", binary)
        dm.configure("3", "")
        exercise(dm.MENU, binary, uninstall=True)
    assert not dm.HOME.exists() and not dm.MENU.exists() and not dm.PROFILE.exists()
    assert not dm.inspect(dm.NAME)
    print("PASS uninstall")


if __name__ == "__main__":
    check()
