#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RustDesk Server for fnOS -- 统一网关后端.

只依赖 Python 标准库。通过 Unix Socket 提供服务，由飞牛统一网关转发
/app/rustdesk-server 下的请求，并从网关注入的 Header 中读取用户身份。
"""

import argparse
import json
import os
import re
import socket
import socketserver
import sqlite3
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs, unquote

APP_VERSION = "0.0.0"  # 兜底值，运行时以已安装的 manifest 为准
MAX_LOG_LINES = 500

CFG = {
    "socket": "",
    "prefix": "/app/rustdesk-server",
    "app_dir": "",
    "var_dir": "",
    "etc_dir": "",
    "bin_dir": "",
    "cmd_script": "",
}

PORTS = [
    ("21115", "TCP", "NAT 类型检测（hbbs 附加端口）"),
    ("21116", "TCP+UDP", "ID 注册 / 心跳 / UDP 打洞（hbbs 主端口）"),
    ("21117", "TCP", "中继（hbbr 主端口）"),
    ("21118", "TCP", "hbbs WebSocket"),
    ("21119", "TCP", "hbbr WebSocket"),
]


# ---------------------------------------------------------------- 工具函数
def detect_version():
    """从已安装的 manifest 读取版本号，避免代码里的常量与实际包版本漂移。"""
    try:
        name = os.environ.get("TRIM_APPNAME", "rustdesk-server")
        with open("/var/apps/%s/manifest" % name, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*version\s*=\s*(\S+)", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return APP_VERSION


def data_dir():
    return os.path.join(CFG["var_dir"], "data")


def run_dir():
    return os.path.join(CFG["var_dir"], "run")


def log_dir():
    return os.path.join(CFG["var_dir"], "logs")


def etc_dir():
    return CFG["etc_dir"]


def settings_path():
    return os.path.join(CFG["etc_dir"], "settings.env")


def read_text(path, limit=0):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.read()
        if limit and len(data) > limit:
            return data[-limit:]
        return data
    except OSError:
        return ""


def read_json_body(handler):
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        return {}
    if length <= 0 or length > 65536:
        return {}
    try:
        return json.loads(handler.rfile.read(length).decode("utf-8", "replace") or "{}")
    except Exception:
        return {}


def pid_of(name):
    path = os.path.join(run_dir(), name + ".pid")
    try:
        with open(path, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def proc_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def started_at(name):
    path = os.path.join(run_dir(), name + ".pid")
    try:
        return int(os.path.getmtime(path))
    except OSError:
        return 0


def bin_path(tool):
    return os.path.join(CFG["bin_dir"], tool)


def binary_version(tool):
    path = bin_path(tool)
    if not os.access(path, os.X_OK):
        return ""
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5)
        first = (out.stdout or out.stderr or "").strip().splitlines()
        return first[0].strip() if first else ""
    except Exception:
        return ""


def read_settings():
    cfg = {"PUBLIC_HOST": "", "RELAY_HOST": "", "ALWAYS_RELAY": "false", "IPV6_ENABLE": "true"}
    for line in read_text(settings_path()).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k in cfg:
            cfg[k] = v.strip()
    return cfg


def write_settings(cfg):
    path = settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = [
        "# 由 RustDesk Server 管理页生成；也可通过「应用设置」中的配置向导修改",
        "PUBLIC_HOST=%s" % cfg.get("PUBLIC_HOST", ""),
        "RELAY_HOST=%s" % cfg.get("RELAY_HOST", ""),
        "ALWAYS_RELAY=%s" % ("true" if str(cfg.get("ALWAYS_RELAY")) == "true" else "false"),
        "IPV6_ENABLE=%s" % ("true" if str(cfg.get("IPV6_ENABLE", "true")) == "true" else "false"),
    ]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def list_addresses(include_ipv6=True):
    """枚举全局 IPv4 / IPv6 地址，跳过容器与虚拟网卡。"""
    v4, v6 = [], []
    skip = ("lo", "docker", "br-", "veth", "virbr", "tun", "tap", "zt", "tailscale", "wg")
    try:
        out = subprocess.run(
            ["ip", "-o", "addr", "show", "scope", "global"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        out = ""
    for line in out.splitlines():
        m = re.match(r"^\d+:\s+(\S+)\s+(inet6?)\s+([0-9a-fA-F:.]+)/(\d+)", line)
        if not m:
            continue
        iface, fam, addr = m.group(1), m.group(2), m.group(3)
        if iface.startswith(skip):
            continue
        if fam == "inet":
            v4.append({"iface": iface, "addr": addr})
        elif include_ipv6 and ":" in addr:
            v6.append({"iface": iface, "addr": addr})
    return v4, v6


def public_key():
    for name in ("id_ed25519.pub",):
        txt = read_text(os.path.join(data_dir(), name)).strip()
        if txt:
            return txt
    return ""


def peer_count():
    path = os.path.join(data_dir(), "db_v2.sqlite3")
    if not os.path.exists(path):
        return 0
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2)
        try:
            return int(con.execute("select count(*) from peer").fetchone()[0])
        finally:
            con.close()
    except Exception:
        return 0


def list_peers(limit=300):
    path = os.path.join(data_dir(), "db_v2.sqlite3")
    if not os.path.exists(path):
        return []
    rows = []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        try:
            cur = con.execute(
                "select id, note, created_at, status, info, user from peer "
                "order by created_at desc limit ?", (limit,)
            )
            for r in cur.fetchall():
                item = {k: r[k] for k in r.keys()}
                ts = item.get("created_at")
                item["created_at_text"] = fmt_ts(ts)
                if isinstance(item.get("info"), (bytes, bytearray)):
                    item["info"] = item["info"].decode("utf-8", "replace")
                rows.append(item)
        finally:
            con.close()
    except Exception:
        return []
    return rows


def fmt_ts(value):
    try:
        n = float(value)
        if n > 1e12:
            n /= 1000.0
        if n <= 0:
            return ""
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(n))
    except (TypeError, ValueError):
        return ""


def status_payload():
    cfg = read_settings()
    hbbs_pid = pid_of("hbbs")
    hbbr_pid = pid_of("hbbr")
    ui_pid = pid_of("ui")
    v4, v6 = list_addresses(cfg.get("IPV6_ENABLE", "true") == "true")
    public_host = cfg.get("PUBLIC_HOST", "")
    hosts = []
    if public_host:
        hosts.append({"type": "public", "label": "对外地址", "host": public_host})
    for a in v4:
        hosts.append({"type": "ipv4", "label": "IPv4 (%s)" % a["iface"], "host": a["addr"]})
    if cfg.get("IPV6_ENABLE", "true") == "true":
        for a in v6:
            hosts.append({"type": "ipv6", "label": "IPv6 (%s)" % a["iface"], "host": "[%s]" % a["addr"]})
    return {
        "app_version": CFG.get("version") or APP_VERSION,
        "now": int(time.time()),
        "services": {
            "hbbs": {"running": proc_alive(hbbs_pid), "pid": hbbs_pid or 0,
                     "started_at": started_at("hbbs"), "version": binary_version("hbbs")},
            "hbbr": {"running": proc_alive(hbbr_pid), "pid": hbbr_pid or 0,
                     "started_at": started_at("hbbr"), "version": binary_version("hbbr")},
            "ui": {"running": proc_alive(ui_pid), "pid": ui_pid or 0},
        },
        "key": public_key(),
        "hosts": hosts,
        "ports": [{"port": p, "proto": pr, "desc": d} for p, pr, d in PORTS],
        "peers": peer_count(),
        "arch": os.uname().machine if hasattr(os, "uname") else "",
        "settings": {
            "PUBLIC_HOST": public_host,
            "RELAY_HOST": cfg.get("RELAY_HOST", ""),
            "ALWAYS_RELAY": cfg.get("ALWAYS_RELAY", "false") == "true",
            "IPV6_ENABLE": cfg.get("IPV6_ENABLE", "true") == "true",
        },
        "paths": {"data": data_dir(), "logs": log_dir()},
    }


def tail_log(name, lines):
    if name not in ("hbbs", "hbbr", "ui", "lifecycle"):
        return ""
    path = os.path.join(log_dir(), name + ".log")
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            back = min(size, max(4096, lines * 200))
            f.seek(size - back)
            data = f.read().decode("utf-8", "replace")
        return "\n".join(data.splitlines()[-lines:])
    except OSError:
        return ""


def cmd_main(action):
    path = CFG.get("cmd_script") or os.path.join(
        "/var/apps", os.environ.get("TRIM_APPNAME", "rustdesk-server"), "cmd", "main")
    if not os.access(path, os.X_OK):
        return False, "未找到生命周期脚本：%s" % path
    try:
        out = subprocess.run([path, action], capture_output=True, text=True, timeout=45,
                             env=dict(os.environ, TRIM_APPDEST=CFG["app_dir"],
                                      TRIM_PKGVAR=CFG["var_dir"],
                                      TRIM_PKGETC=CFG["etc_dir"]))
        msg = (out.stdout or "") + (out.stderr or "")
        return out.returncode == 0, msg.strip()
    except Exception as exc:
        return False, str(exc)


def run_doctor(host):
    path = bin_path("rustdesk-utils")
    if not os.access(path, os.X_OK):
        return {"ok": False, "message": "找不到 rustdesk-utils", "lines": []}
    target = (host or "").strip()
    if not target:
        return {"ok": False, "message": "请填写要检测的地址", "lines": []}
    if not re.match(r"^[A-Za-z0-9.:\[\]_-]+$", target):
        return {"ok": False, "message": "地址格式不合法", "lines": []}
    target = target.strip("[]")
    try:
        out = subprocess.run([path, "doctor", target], capture_output=True, text=True, timeout=45)
        raw = (out.stdout or "") + (out.stderr or "")
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "检测超时（45 秒）", "lines": []}
    except Exception as exc:
        return {"ok": False, "message": str(exc), "lines": []}
    lines = [ln.rstrip() for ln in raw.splitlines() if ln.strip()]
    # 21114 是 RustDesk Server Pro 的控制台端口，OSS 版不监听，不计入判定
    relevant = [ln for ln in lines if "21114" not in ln]
    ok_count = len([ln for ln in relevant if "OK in" in ln])
    fail_count = len([ln for ln in relevant if ": ERROR" in ln])
    if any("21114" in ln and "ERROR" in ln for ln in lines):
        lines.append("提示：21114 是 Pro 版控制台端口，开源版不需要，可忽略。")
    return {"ok": fail_count == 0 and ok_count > 0, "lines": lines,
            "ok_count": ok_count, "fail_count": fail_count,
            "message": "全部端口可达" if fail_count == 0 and ok_count else
                       ("%d 项可达，%d 项不可达" % (ok_count, fail_count))}


# ---------------------------------------------------------------- HTTP 层
class UnixHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    address_family = socket.AF_UNIX
    allow_reuse_address = True

    def server_bind(self):
        if os.path.exists(self.server_address):
            os.unlink(self.server_address)
        self.socket.bind(self.server_address)
        os.chmod(self.server_address, 0o660)
        self.server_name = "fnos"
        self.server_port = 0

    def get_request(self):
        request, _ = self.socket.accept()
        return request, ("unix", 0)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, TimeoutError)):
            return  # 网关或客户端提前断开连接属于常态，不写堆栈
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server_version = "RustDeskServerUI/" + APP_VERSION
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    # -- helpers ---------------------------------------------------
    def is_admin(self):
        return (self.headers.get("X-Trim-Isadmin") or "").lower() == "true"

    def current_user(self):
        return self.headers.get("X-Trim-Username") or ""

    def route_path(self):
        path = urlparse(self.path).path
        prefix = CFG["prefix"].rstrip("/")
        if prefix and path.startswith(prefix):
            path = path[len(prefix):]
        return path or "/"

    def send_json(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, html, code=200):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # -- routes ----------------------------------------------------
    def do_GET(self):
        path = self.route_path()
        if path in ("/", "/index.html"):
            html = read_text(os.path.join(CFG["app_dir"], "ui", "index.html"))
            if not html:
                return self.send_html("<h1>UI 文件缺失</h1>", 500)
            return self.send_html(html)

        if path == "/api/status":
            return self.send_json(status_payload())

        if path == "/api/peers":
            return self.send_json({"peers": list_peers()})

        if path == "/api/logs":
            qs = parse_qs(urlparse(self.path).query)
            name = (qs.get("name") or ["hbbs"])[0]
            try:
                lines = int((qs.get("lines") or ["200"])[0])
            except ValueError:
                lines = 200
            lines = max(20, min(lines, MAX_LOG_LINES))
            return self.send_json({"name": name, "content": tail_log(name, lines)})

        if path == "/api/health":
            return self.send_json({"ok": True, "ts": int(time.time())})

        return self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.route_path()
        if not self.is_admin():
            return self.send_json({"error": "需要 NAS 管理员权限"}, 403)

        if path == "/api/doctor":
            body = read_json_body(self)
            return self.send_json(run_doctor(body.get("host")))

        if path == "/api/config":
            body = read_json_body(self)
            cfg = read_settings()
            for key in ("PUBLIC_HOST", "RELAY_HOST"):
                if key in body:
                    val = str(body.get(key) or "").strip()
                    if val and not re.match(r"^[A-Za-z0-9.:\[\]_-]+$", val):
                        return self.send_json({"ok": False, "message": "%s 格式不合法" % key}, 400)
                    cfg[key] = val
            for key in ("ALWAYS_RELAY", "IPV6_ENABLE"):
                if key in body:
                    cfg[key] = "true" if body.get(key) is True else "false"
            try:
                write_settings(cfg)
            except Exception as exc:
                return self.send_json({"ok": False, "message": "写入失败：%s" % exc}, 500)
            restart = body.get("restart") is True
            msg = "配置已保存"
            if restart:
                ok, out = cmd_main("restart")
                msg = "配置已保存并重启服务" if ok else "配置已保存，但重启失败：%s" % out
            return self.send_json({"ok": True, "message": msg})

        if path == "/api/action":
            body = read_json_body(self)
            action = str(body.get("action") or "")
            if action in ("start", "stop", "restart"):
                ok, out = cmd_main(action)
                return self.send_json({"ok": ok, "message": out or ("已执行 %s" % action)})
            return self.send_json({"ok": False, "message": "不支持的操作"}, 400)

        return self.send_json({"error": "not found"}, 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--prefix", default="/app/rustdesk-server")
    ap.add_argument("--app-dir", required=True)
    ap.add_argument("--var-dir", required=True)
    ap.add_argument("--etc-dir", required=True)
    ap.add_argument("--bin-dir", required=True)
    ap.add_argument("--cmd-script", default="")
    args = ap.parse_args()

    CFG["version"] = detect_version()
    Handler.server_version = "RustDeskServerUI/" + CFG["version"]

    CFG.update({
        "socket": args.socket,
        "prefix": args.prefix.rstrip("/"),
        "app_dir": args.app_dir,
        "var_dir": args.var_dir,
        "etc_dir": args.etc_dir,
        "bin_dir": args.bin_dir,
        "cmd_script": args.cmd_script,
    })

    sock_dir = os.path.dirname(args.socket)
    if sock_dir and not os.path.isdir(sock_dir):
        os.makedirs(sock_dir, exist_ok=True)
    if os.path.exists(args.socket):
        os.unlink(args.socket)

    server = UnixHTTPServer(args.socket, Handler)
    os.chmod(args.socket, 0o660)
    print("rustdesk-server ui listening on %s (prefix %s)" % (args.socket, CFG["prefix"]),
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.server_close()
        finally:
            if os.path.exists(args.socket):
                try:
                    os.unlink(args.socket)
                except OSError:
                    pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
