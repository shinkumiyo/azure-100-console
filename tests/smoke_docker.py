"""Destructive integration test. Run only on a disposable GitHub-hosted runner."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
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
    with patch.object(sys.stdin, "isatty", return_value=False), patch("builtins.print"):
        # Don't log the generated credentials or private URLs.
        with open(os.devnull, "w") as sink:
            old = os.dup(1)
            os.dup2(sink.fileno(), 1)
            try:
                dm.install(ROOT, rev)
            finally:
                os.dup2(old, 1)
                os.close(old)
    print("PASS image build, bootstrap, private entry")
    entry = dm.config()["AZURE_MANAGER_ENTRY"]
    subprocess.run([dm.MENU, "6", "192.0.2.10"], check=True)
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
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "Caddyfile"
        cfg.write_text(dm.caddyfile("panel.example.org"))
        subprocess.run(["docker", "run", "--rm", "--network", "none", "-v",
                        f"{cfg}:/etc/caddy/Caddyfile:ro", dm.CADDY, "caddy", "validate",
                        "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"], check=True)
    print("PASS proxy modes and Caddy validation")
    with patch("builtins.input", return_value="UNINSTALL"):
        dm.menu(["8"])
    assert not dm.HOME.exists() and not dm.MENU.exists() and not dm.PROFILE.exists()
    assert not dm.inspect(dm.NAME)
    print("PASS uninstall")


if __name__ == "__main__":
    check()
