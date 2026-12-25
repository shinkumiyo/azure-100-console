"""Gracefully reload a host Caddy started outside the standard system service."""
import http.client
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

ROUTE_ID = "azure-100-console-https"


def trusted_file(path):
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise RuntimeError("无法确认 Caddy 文件路径，请选 2 手动接入。")
    for item in (path, *path.parents):
        st = item.lstat()
        if st.st_uid or st.st_mode & 0o022 or stat.S_ISLNK(st.st_mode):
            raise RuntimeError("Caddy 文件或上级目录允许非管理员修改，已停止自动接入。")


def claims_host(obj, host):
    """Check adapted routes, including imports, multi-host sites and wildcards."""
    if isinstance(obj, list):
        return any(claims_host(v, host) for v in obj)
    if not isinstance(obj, dict):
        return False
    names = obj.get("host")
    if isinstance(names, list):
        for name in names:
            if not isinstance(name, str):
                continue
            parts = name.lower().rstrip(".").split(".")
            target = host.split(".")
            if len(parts) == len(target) and all(a == "*" or a == b for a, b in zip(parts, target)):
                return True
    return any(claims_host(v, host) for v in obj.values())


def https_server(config):
    servers = config.get("apps", {}).get("http", {}).get("servers", {})
    matches = [(name, server) for name, server in servers.items()
               if any(addr in (":443", "0.0.0.0:443", "[::]:443") for addr in server.get("listen", []))]
    if len(matches) != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]+", matches[0][0]):
        raise RuntimeError("无法唯一确定 Caddy 的 HTTPS 站点，已保留现有配置。请选 2 手动接入。")
    name, server = matches[0]
    if not isinstance(server.get("routes"), list):
        raise RuntimeError("现有 HTTPS 服务未配置站点，已停止接入。")
    return name, server["routes"]


def panel_route(config, host):
    _, routes = https_server(config)
    matches = [r for r in routes if r.get("match") == [{"host": [host]}]]
    if len(matches) != 1 or not matches[0].get("terminal"):
        raise RuntimeError("无法单独识别面板站点，请检查域名是否被合并到其他站点。")
    return matches[0]


def overlay(live, before, after, old_host, host, tagged=False):
    """Modify only our exact host on the existing TLS listener. Preserve route order."""
    result = deepcopy(live)
    name, routes = https_server(result)
    pos = 0
    if old_host and claims_host(result, old_host):
        old = panel_route(before, old_host)
        if dict(old, **{"@id": ROUTE_ID}) in routes:
            old = dict(old, **{"@id": ROUTE_ID})
        if routes.count(old) != 1:
            raise RuntimeError("运行中的面板站点已被其他工具更改，未覆盖。")
        pos = routes.index(old)
        routes.pop(pos)
    if host:
        if claims_host(result, host):
            raise RuntimeError("运行中的站点或通配符已使用此域名，请更换域名。")
        new = panel_route(after, host)
        if tagged:
            if any(r.get("@id") == ROUTE_ID for r in routes):
                raise RuntimeError("已有同名面板路由，未修改。")
            new = {**new, "@id": ROUTE_ID}
        routes.insert(pos, new)
    return name, result


class SharedCaddy:
    def __init__(self, info):
        self.pid = info["pid"]
        proc = Path("/proc") / self.pid
        self.path = Path(info["config"])
        self.binary = Path(os.readlink(proc / "exe"))
        if (not info["supported"] or not (proc / "root").samefile("/") or
                self.binary.name != "caddy" or not self.binary.samefile(proc / "exe")):
            raise RuntimeError("仅支持同机运行、明确指定 Caddyfile 的 Caddy，请选 2 手动接入。")
        trusted_file(self.path)
        trusted_file(self.binary)
        if self.path.stat().st_nlink != 1:
            raise RuntimeError("共享配置具有多个硬链接，未修改。")
        # Run the Caddyfile adapter under the daemon's identity, never argv[0].
        status = (proc / "status").read_text().splitlines()
        ids = {s.split(":")[0]: int(s.split()[2]) for s in status if s.startswith(("Uid:", "Gid:"))}
        self.identity = {"user": ids["Uid"], "group": ids["Gid"], "extra_groups": []}
        self.socket = None

    def adapt(self, data):
        # A real sibling file preserves relative imports and works on versions
        # whose "adapt" subcommand treats "-" as a literal file name.
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".az100-") as candidate:
            candidate.write(data)
            candidate.flush()
            os.fchown(candidate.fileno(), self.identity["user"], self.identity["group"])
            os.fchmod(candidate.fileno(), 0o400)
            result = subprocess.run(
                [str(self.binary), "adapt", "--config", candidate.name, "--adapter", "caddyfile"],
                cwd=self.path.parent, capture_output=True, timeout=30, **self.identity)
        if result.returncode:
            raise RuntimeError("现有 Caddy 无法解析站点配置，已保留原文件。请检查域名冲突和导入文件。")
        return json.loads(result.stdout)

    def request(self, data=None, path=None, etag=None, method=None):
        # Never send a site's configuration to another Caddy instance or a remote address.
        addr, port = self.socket
        listeners = subprocess.run(["ss", "-Hlntp", f"sport = :{port}"], text=True,
                                   capture_output=True, check=True, timeout=5).stdout
        candidates = (addr,) if addr != "localhost" else ("127.0.0.1", "[::1]")
        matched = [(host_addr, line) for host_addr in candidates
                   for line in listeners.splitlines() if f"{host_addr}:{port}" in line.split()]
        if len(matched) != 1 or set(re.findall(r"pid=(\d+)", matched[0][1])) != {self.pid}:
            raise RuntimeError("无法确认现有 Caddy 的本机管理端口，未向其他服务发送配置。")
        target_addr = matched[0][0].strip("[]")
        conn = http.client.HTTPConnection(target_addr, port, timeout=45)
        try:
            headers = {"Host": self.admin_host, "Content-Type": "application/json"}
            if data is None and not method:
                conn.request("GET", path or "/config/", headers=headers)
            else:
                if etag:
                    headers["If-Match"] = etag
                body = json.dumps(data).encode() if data is not None else None
                conn.request(method or ("PATCH" if path else "POST"), path or "/load", body, headers)
            response = conn.getresponse()
            if response.status == 412:
                raise RuntimeError("其他工具刚刚更新了 Caddy，未覆盖新配置。请稍后重试。")
            if not 200 <= response.status < 300:
                raise RuntimeError("现有 Caddy 拒绝读取或重载配置，请检查管理接口和站点配置。")
            if data is None and not method:
                self.etag = response.getheader("ETag")
                return json.loads(response.read())
        except http.client.HTTPException as exc:
            raise RuntimeError("Caddy 本机管理接口未正常响应。") from exc
        finally:
            conn.close()

    def prepare(self, before, after, host, old_host=""):
        self.previous = self.adapt(before)
        admin = self.previous.get("admin", {})
        self.admin_host = admin.get("listen", "localhost:2019")
        listen = re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\]):(\d+)", self.admin_host)
        if admin.get("disabled") or not listen:
            raise RuntimeError("现有 Caddy 未启用本机重载接口。请选 2 手动接入，无需开放管理端口。")
        host_part = self.admin_host.rpartition(":")[0]
        self.socket = ("localhost" if host_part == "localhost" else host_part, int(listen[1]))
        if host and host != old_host and claims_host(self.previous, host):
            raise RuntimeError("该域名已由其他站点或通配符使用，请换一个域名。")
        self.next = self.adapt(after)
        if self.next.get("admin", {}) != admin:
            raise RuntimeError("重载会改变 Caddy 管理接口，已取消。")
        live = self.request()
        self.route_path = None
        if live != self.previous:
            name, target = overlay(live, self.previous, self.next, old_host, host, tagged=not self.etag)
            self.route_path = f"/config/apps/http/servers/{name}/routes"
            self.previous, self.next = live, target
            print("检测到独立运行的站点配置，仅更新面板域名对应的路由。")

    def reload(self, rollback=False):
        source, target = (self.next, self.previous) if rollback else (self.previous, self.next)
        current = self.request()
        if current == target:
            return
        if self.route_path:
            _, expected = https_server(source)
            _, updated = https_server(target)
            routes = self.request(path=self.route_path)
            if routes == updated:
                return
            if current != source or routes != expected:
                raise RuntimeError("其他工具更新了运行配置，未覆盖已有站点。")
            if self.etag:
                self.request(updated, path=self.route_path, etag=self.etag)
            else:
                # Older Caddy has no ETag. Never replace the route list or delete by position.
                old = next((r for r in expected if r.get("@id") == ROUTE_ID), None)
                new = next((r for r in updated if r.get("@id") == ROUTE_ID), None)
                if old and [r for r in expected if r != old] == [r for r in updated if r != new]:
                    self.request(new, path="/id/" + ROUTE_ID, method="PATCH" if new else "DELETE")
                elif new and not old and updated == [new] + expected:
                    self.request(new, path=self.route_path + "/0", method="PUT")
                else:
                    raise RuntimeError("此版本的 Caddy 无法安全定位旧路由，已保留原配置。")
            return
        if current != source:
            raise RuntimeError("其他工具更新了运行配置，已停止重载，请核对 Caddy 站点。")
        # /load provisions the entire candidate before switching. No stop/restart.
        self.request(target)
