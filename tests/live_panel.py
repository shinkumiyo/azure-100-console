"""Loopback-only checks for an isolated GitHub-hosted deployment."""
import http.cookiejar
import re
import secrets
import subprocess
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler


def capture(*args, answer=""):
    # Never publish generated URLs, usernames, or passwords in job logs.
    return subprocess.run(args, input=answer, capture_output=True, text=True, check=True).stdout


def verify_install_summary(output, entry):
    # Never include credentials or the access URL in assertion messages.
    assert output.count("管理员：") == output.count("临时密码：") == 1
    assert 0 <= output.index("部署完成") < output.index(entry) < output.index("管理员：") < output.index("临时密码：")
    assert output.rstrip().endswith("首次登录必须修改用户名和密码。")


def verify(output, entry, existing=None):
    client = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
    base = "http://127.0.0.1:7777/"
    def request(path, page=None, **fields):
        data = None
        if page is not None:
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
            data = urlencode(dict(csrf_token=csrf, **fields)).encode()
        with client.open(base + path, data=data, timeout=12) as r:
            return r.geturl(), r.read().decode()

    url, login = request(entry)
    assert url == base + "login"
    if existing:
        url, _ = request("login", login, username=existing[0], password=existing[1])
        assert url == base
    else:
        user = re.search(r"管理员：(\S+)", output)[1]
        temp = re.search(r"临时密码：(\S+)", output)[1]
        url, edit = request("login", login, username=user, password=temp)
        assert url == base + "first-password"
        pw = "Az9!" + secrets.token_urlsafe(21)
        existing = ("demo-owner", pw)
        url, page = request("first-password", edit, username=existing[0], password=pw, confirm=pw)
        if user == existing[0]:
            assert url.startswith(base + "settings")
        else:
            assert url == base + "first-security" and 'id="skip-protection"' in page
            assert request("fleet")[0] == url
            url, _ = request("first-security", page, action="skip")
            assert url == base
    for path in ("vm/create", "fleet", "settings?tab=storage"):
        url, body = request(path)
        assert url == base + path and "Azure 100 Console" in body
    print("PASS interactive login and authenticated pages")
    return existing
