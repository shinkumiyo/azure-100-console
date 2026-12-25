"""Run separately with Python and a local Caddy binary. No system trust changes."""
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests
from werkzeug.serving import make_server, WSGIRequestHandler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.caddy_manager import caddyfile


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


def check(client, base, entry, username, password):
    def csrf(response):
        return re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]

    def post(path, page, **form):
        return client.post(base + path, timeout=6, data=dict(form, csrf_token=csrf(page)))

    response = client.get(base + "/", timeout=5)
    assert response.status_code == 404 and response.headers["X-Console-Entry"] == "required"
    assert entry not in response.text
    page = client.get(base + "/" + entry, timeout=6)
    assert page.url == base + "/login" and 'class="http-warning"' not in page.text
    assert all(cookie.secure for cookie in client.cookies) and len(client.cookies)
    print("PASS  HTTPS, private entry, secure cookies")
    page = post("/login", page, username=username, password=password)
    assert page.url == base + "/first-password"
    page = post("/first-password", page, username="new-owner", password="7"*12, confirm="7"*12)
    assert page.url == base + "/first-password" and "6 个不同字符" in page.text
    print("PASS  forced change and weak password rejection")
    new = "Demo!" + secrets.token_urlsafe(20)
    page = post("/first-password", page, username=username, password=new, confirm=new)
    assert page.url == base + "/first-password"
    page = post("/first-password", page, username="new-owner", password=new, confirm=new)
    assert page.url == base + "/first-security" and "factor-settings" in page.text and "注册 Passkey" in page.text
    assert client.get(base + "/fleet", timeout=6).url == page.url
    page = post("/first-security", page, action="skip")
    assert page.url == base + "/"
    print("PASS  changed username and password, offered HTTPS enrollment, skipped to dashboard")
    page = post("/logout", page)
    page = post("/login", page, username=username, password=password)
    assert page.url == base + "/login" and "用户名或密码错误" in page.text
    page = post("/login", page, username=username, password=new)
    assert page.url == base + "/login"
    page = post("/login", page, username="new-owner", password=new)
    assert page.status_code == 200 and page.url == base + "/"
    print("PASS  old password rejected, new password accepted")


def simulate(binary, folder):
    os.chdir(folder)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"https://localhost:{port}"
    entry = secrets.token_urlsafe(32)
    env = {k:v for k,v in os.environ.items() if not k.startswith("AZURE_MANAGER_")}
    env.update(PYTHONPATH=str(ROOT / "azure") + os.pathsep + env.get("PYTHONPATH",""),
               AZURE_MANAGER_DATABASE_URI="sqlite:///" + (folder/"test.db").as_posix(),
               HOME=str(folder), APPDATA=str(folder), LOCALAPPDATA=str(folder),
               XDG_DATA_HOME=str(folder), XDG_CONFIG_HOME=str(folder))
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "flask", "--app", "app",
                             "bootstrap-admin"], capture_output=True, env=env, check=True)
    username, password = re.findall("：([^\\s]+)", result.stdout.decode("utf8"))[:2]
    print("PASS  bootstrap-admin on disposable database")
    os.environ.update(env, AZURE_MANAGER_ENTRY=entry, AZURE_MANAGER_REQUIRE_ENTRY="true",
                      AZURE_MANAGER_TRUST_PROXY="true", AZURE_MANAGER_SECURE_COOKIE="true",
                      AZURE_MANAGER_ORIGIN=base)
    os.environ.pop("AZURE_MANAGER_MASTER_KEY", None)
    sys.path.insert(0, str(ROOT / "azure"))
    from app import app
    server = make_server("127.0.0.1", 0, app, request_handler=Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = caddyfile("panel.example.org")
    cfg = folder / "Caddyfile"
    cfg.write_text(config)
    subprocess.run([binary,"validate","--config",cfg], env=env, capture_output=True, check=True)
    print("PASS  production Caddyfile validation")
    config = config.replace("admin off", "admin off\n    skip_install_trust\n    auto_https disable_redirects")
    config = config.replace("panel.example.org {", base + " {\n    bind 127.0.0.1\n    tls internal")
    cfg.write_text(config.replace("127.0.0.1:7777", f"127.0.0.1:{server.server_port}"))
    with (folder / "caddy.log").open("wb") as log:
        proc = subprocess.Popen([binary,"run","--config",cfg], env=env, stdout=log, stderr=log)
        try:
            with requests.Session() as client:
                client.trust_env = False
                for _ in range(60):
                    if proc.poll() is not None:
                        raise RuntimeError("Caddy startup failed")
                    cert = next(folder.rglob("root.crt"), None)
                    if cert:
                        client.verify = str(cert)
                        try:
                            client.get(base, timeout=1)
                            break
                        except requests.ConnectionError:
                            pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError("Local TLS unavailable")
                check(client, base, entry, username, password)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    original = Path.cwd()
    with tempfile.TemporaryDirectory() as folder:
        try:
            simulate(Path(sys.argv[1]).resolve(), Path(folder))
        finally:
            os.chdir(original)
