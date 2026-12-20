"""Destructive integration test. Run only on a disposable GitHub-hosted runner."""
import os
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
    subprocess.run([sys.executable, "-I", "deploy/docker_manager.py", "install", rev],
                   check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL)
    print("PASS checked-out installer, image build, bootstrap, private entry")
    entry = dm.config()["AZURE_MANAGER_ENTRY"]
    subprocess.run([dm.MENU, "6", "192.0.2.10"], check=True)
    subprocess.run([dm.MENU, "4"], input="RESET\n", text=True, check=True, stdout=subprocess.DEVNULL)
    dm.ready()
    with patch("builtins.input", return_value="y"):
        dm.menu(["7"])
    with patch.object(dm, "build", return_value=dm.owned(dm.NAME, dm.NAME)["Image"]):
        dm.upgrade(ROOT, rev)
    assert dm.config()["AZURE_MANAGER_ENTRY"] == entry
    print("PASS restart, IP unlock, upgrade")
    # Don't request an ACME certificate or advertise a public domain from CI.
    dm.configure("2", "panel.example.org")
    with patch("builtins.input", return_value="SSH"):
        dm.configure("3", "")
    # Exercise the real TLS path without requesting a public certificate.
    cfg = dm.caddyfile("panel.example.test").replace("    reverse_proxy", "    tls internal\n    reverse_proxy")
    ca = dm.HOME / "certs/caddy/pki/authorities/local/root.crt"
    with patch.object(dm, "caddyfile", return_value=cfg), patch.dict(os.environ, CURL_CA_BUNDLE=str(ca)):
        dm.configure("1", "panel.example.test")
    assert dm.owned(dm.PROXY, dm.PROXY)["State"]["Running"]
    assert dm.config()["AZURE_MANAGER_ENTRY"] == entry
    print("PASS actual Caddy container, local TLS, existing proxy and SSH modes")
    with patch("builtins.input", return_value="UNINSTALL"):
        dm.menu(["8"])
    assert not dm.HOME.exists() and not dm.MENU.exists() and not dm.PROFILE.exists()
    assert not dm.inspect(dm.NAME)
    print("PASS uninstall")


if __name__ == "__main__":
    check()
