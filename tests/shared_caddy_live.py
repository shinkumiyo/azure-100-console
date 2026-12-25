"""Run against a private, real Caddy on disposable GitHub-hosted machines."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

from live_panel import capture


def exercise(menu, binary, uninstall=False):
    assert os.geteuid() == 0 and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    with tempfile.TemporaryDirectory(dir="/etc", prefix="az100-proxy-") as temp:
        root = Path(temp)
        exe = root / "bin/caddy"
        exe.parent.mkdir()
        shutil.copy2(binary, exe)
        cfg = root / "caddy/Caddyfile"
        cfg.parent.mkdir()
        original = b"{\n local_certs\n skip_install_trust\n}\nimport sites/*.caddy\n"
        cfg.write_bytes(original)
        sites = cfg.parent / "sites"
        sites.mkdir()
        imported = sites / "existing.caddy"
        imported.write_text("http://127.0.0.1:80 {\n respond existing\n}\n"
                            "existing.custom.test {\n respond live-site\n}\n")
        ca = root / "data/caddy/pki/authorities/local/root.crt"
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"))
        proc = subprocess.Popen([exe, "run", "--config", cfg, "--adapter", "caddyfile"],
                                cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                if proc.poll() is not None:
                    raise RuntimeError("Custom Caddy did not start")
                if subprocess.run(["curl", "-fs", "http://127.0.0.1/"], capture_output=True).stdout == b"existing":
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("Existing site did not respond")
            with patch.dict(os.environ, CURL_CA_BUNDLE=str(ca)):
                def check_existing():
                    assert capture("curl", "--noproxy", "*", "--resolve", "existing.custom.test:443:127.0.0.1",
                                   "-fsS", "https://existing.custom.test/") == "live-site"
                # The owner staged a file edit. It must not become live when attaching our domain.
                pending = imported.read_text().replace("live-site", "unpublished")
                imported.write_text(pending)
                try:
                    output = capture(menu, "4", answer="1\npanel.custom.test\n")
                except subprocess.CalledProcessError as exc:
                    for line in exc.stderr.splitlines():
                        if line.startswith(("未完成配置", "操作未完成", "RuntimeError:")):
                            print(line[:150])
                    raise
                assert "复用现有 Caddy" in output
                assert "仅更新面板域名" in output
                check_existing()
                assert cfg.read_bytes().startswith(original)
                assert cfg.read_bytes().count(b"panel.custom.test {") == 1
                assert capture("curl", "-fsS", "http://127.0.0.1/") == "existing"
                if uninstall:
                    capture(menu, "8", answer="Y\n")
                else:
                    capture(menu, "4", answer="3\nY\n")
            assert proc.poll() is None and cfg.read_bytes() == original
            assert imported.read_text() == pending
            with patch.dict(os.environ, CURL_CA_BUNDLE=str(ca)):
                check_existing()
            assert capture("curl", "-fsS", "http://127.0.0.1/") == "existing"
            print("PASS custom Caddy, live HTTPS preserved with differing imported file, exact restoration")
        finally:
            proc.terminate()
            proc.wait(timeout=15)
