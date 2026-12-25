"""Gracefully reload a host Caddy started outside the standard system service."""
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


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

    def request(self, data=None):
        # Never send a site's configuration to another Caddy instance or a remote address.
        addr, port = self.socket
        listeners = subprocess.run(["ss", "-Hlntp", f"sport = :{port}"], text=True,
                                   capture_output=True, check=True, timeout=5).stdout
        rows = [line for line in listeners.splitlines() if f"{addr}:{port}" in line.split()]
        if len(rows) != 1 or set(re.findall(r"pid=(\d+)", rows[0])) != {self.pid}:
            raise RuntimeError("无法确认现有 Caddy 的本机管理端口，未向其他服务发送配置。")
        conn = http.client.HTTPConnection(addr, port, timeout=45)
        try:
            headers = {"Host": f"localhost:{port}", "Content-Type": "application/json"}
            if data is None:
                conn.request("GET", "/config/", headers=headers)
            else:
                conn.request("POST", "/load", json.dumps(data).encode(), headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise RuntimeError("现有 Caddy 拒绝读取或重载配置，请检查管理接口和站点配置。")
            if data is None:
                return json.loads(response.read())
        except http.client.HTTPException as exc:
            raise RuntimeError("Caddy 本机管理接口未正常响应。") from exc
        finally:
            conn.close()

    def prepare(self, before, after, host):
        self.previous = self.adapt(before)
        admin = self.previous.get("admin", {})
        listen = re.fullmatch(r"(?:localhost|127\.0\.0\.1):(\d+)", admin.get("listen", "localhost:2019"))
        if admin.get("disabled") or not listen:
            raise RuntimeError("现有 Caddy 未启用本机重载接口。请选 2 手动接入，无需开放管理端口。")
        self.socket = ("127.0.0.1", int(listen[1]))
        if host and claims_host(self.previous, host):
            raise RuntimeError("该域名已由其他站点或通配符使用，请换一个域名。")
        self.next = self.adapt(after)
        if self.next.get("admin", {}) != admin:
            raise RuntimeError("重载会改变 Caddy 管理接口，已取消。")
        if self.request() != self.previous:
            raise RuntimeError("Caddy 运行配置与文件不一致，未修改。请先用原管理工具同步。")

    def reload(self, rollback=False):
        source, target = (self.next, self.previous) if rollback else (self.previous, self.next)
        current = self.request()
        if current == target:
            return
        if current != source:
            raise RuntimeError("其他工具更新了运行配置，已停止重载，请核对 Caddy 站点。")
        # /load provisions the entire candidate before switching. No stop/restart.
        self.request(target)
