#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RustDesk Server for fnOS -- 统一网关后端.

只依赖 Python 标准库。通过 Unix Socket 提供服务，由飞牛统一网关转发
/app/rustdesk-server 下的请求，并从网关注入的 Header 中读取用户身份。
"""

import argparse
import base64
import binascii
import json
import os
import re
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs, unquote

APP_VERSION = "0.0.0"  # 兜底值，运行时以已安装的 manifest 为准
MAX_LOG_LINES = 500
DEFAULT_HBBS_PORT = 21116
DEFAULT_HBBR_PORT = 21117

CFG = {
    "socket": "",
    "prefix": "/app/rustdesk-server",
    "app_dir": "",
    "var_dir": "",
    "etc_dir": "",
    "bin_dir": "",
    "cmd_script": "",
}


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


def log_ui(msg):
    """把关键操作写进 ui.log，便于用户反馈时定位问题。"""
    try:
        os.makedirs(log_dir(), exist_ok=True)
        with open(os.path.join(log_dir(), "ui.log"), "a", encoding="utf-8") as f:
            f.write("%s - %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def settings_path():
    return os.path.join(CFG["etc_dir"], "settings.env")


def peer_notes_path():
    """设备备注单独存放，不写 hbbs 的 db_v2.sqlite3，避免抢锁或被升级覆盖。"""
    return os.path.join(etc_dir(), "peer-notes.json")


def read_peer_notes():
    try:
        raw = read_text(peer_notes_path())
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v).strip() for k, v in data.items() if str(v).strip()}
    except Exception:
        return {}


def write_peer_notes(notes):
    path = peer_notes_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(notes, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def valid_port(value, default):
    """hbbs 要求端口 >=3；额外监听端口为 port+2，因此上限留到 65533。"""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return n if 3 <= n <= 65533 else default


def port_settings(cfg):
    return (valid_port(cfg.get("HBBS_PORT"), DEFAULT_HBBS_PORT),
            valid_port(cfg.get("HBBR_PORT"), DEFAULT_HBBR_PORT))


def port_list(cfg):
    hbbs, hbbr = port_settings(cfg)
    return [
        {"port": hbbs - 1, "proto": "TCP", "desc": "NAT 类型检测（hbbs PORT-1）"},
        {"port": hbbs, "proto": "TCP+UDP", "desc": "ID 注册 / 心跳 / UDP 打洞（hbbs 主端口）"},
        {"port": hbbr, "proto": "TCP", "desc": "中继（hbbr 主端口）"},
        {"port": hbbs + 2, "proto": "TCP", "desc": "hbbs WebSocket（PORT+2）"},
        {"port": hbbr + 2, "proto": "TCP", "desc": "hbbr WebSocket（PORT+2）"},
    ]


KEY_LABEL_RE = re.compile(
    r"^(?:public\s*key|pub\s*key|pub|公钥|服务器公钥|secret\s*key|private\s*key|sk|私钥|服务器私钥)"
    r"\s*[:：]\s*(.+)$", re.I)


def decode_key_bytes(value):
    """宽松解码 Key：标准 / URL-safe base64、有/无填充、十六进制都可以。

    hbbs 自身用标准 base64 解码 64 字节私钥，所以这里统一转成带填充的
    标准 base64 再交给它，避免 '-' '_' 或无填充的写法在服务侧失效。
    """
    s = re.sub(r"\s+", "", str(value or "")).replace("：", ":")
    if not s:
        raise ValueError("内容为空")
    if re.fullmatch(r"[0-9a-fA-F]{64}", s):
        return bytes.fromhex(s)
    if re.fullmatch(r"[0-9a-fA-F]{128}", s):
        return bytes.fromhex(s)
    s = s.replace("-", "+").replace("_", "/")
    s += "=" * ((-len(s)) % 4)
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("不是 base64 或十六进制")


def parse_key(raw):
    """解析用户填写的 Key，返回 (传给 -k 的值, 对外公钥, 类型, 错误)。

    支持：
      · 公钥 / 私钥的 base64（标准、URL-safe、无填充）或十六进制；
      · rustdesk-utils genkeypair 的 Public Key / Secret Key 两行输出（中英文冒号均可）；
      · hbbs 本身也允许的任意字符串 Key（视为普通文本 Key，无签名能力）。
    若同时给出私钥和公钥，会校验两者是否匹配，优先返回私钥保留签名能力。
    """
    text = (raw or "").strip()
    if not text:
        return "", "", "auto", ""

    tokens = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = KEY_LABEL_RE.match(line)
        if m:
            line = m.group(1).strip()
        if line:
            tokens.append(line.split()[0])  # 容忍行尾备注

    pub = secret = plain = ""
    for tok in tokens:
        try:
            data = decode_key_bytes(tok)
        except ValueError:
            if not plain and re.fullmatch(r"[A-Za-z0-9_@.=-]{6,256}", tok):
                plain = tok
            continue
        if len(data) == 64 and not secret:
            secret = base64.b64encode(data).decode("ascii")
        elif len(data) == 32 and not pub:
            pub = base64.b64encode(data).decode("ascii")

    if not pub and not secret:
        if plain:
            return plain, plain, "text", ""
        return "", "", "", "Key 应是 32 字节公钥 / 64 字节私钥的 base64（或十六进制），" \
                          "或 genkeypair 的两行输出"

    derived = ""
    if secret:
        raw_secret = base64.b64decode(secret)
        derived = base64.b64encode(raw_secret[32:]).decode("ascii")
    if pub and derived and derived != pub:
        return "", "", "", "公钥与私钥不匹配，请核对后重新填写"
    if secret:
        return secret, derived, "secret", ""
    return pub, pub, "public", ""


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


_VERSION_CACHE = {}


def binary_version(tool):
    path = bin_path(tool)
    if not os.access(path, os.X_OK):
        return ""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0
    cached = _VERSION_CACHE.get(tool)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5)
        first = (out.stdout or out.stderr or "").strip().splitlines()
        ver = first[0].strip() if first else ""
    except Exception:
        ver = ""
    _VERSION_CACHE[tool] = (mtime, ver)
    return ver


def read_settings():
    cfg = {
        "PUBLIC_HOST": "", "RELAY_HOST": "", "ALWAYS_RELAY": "false", "IPV6_ENABLE": "true",
        "SERVER_KEY": "", "HBBS_PORT": "", "HBBR_PORT": "",
    }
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
        "SERVER_KEY=%s" % cfg.get("SERVER_KEY", ""),
        "HBBS_PORT=%s" % cfg.get("HBBS_PORT", ""),
        "HBBR_PORT=%s" % cfg.get("HBBR_PORT", ""),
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


def public_key(cfg=None):
    cfg = cfg if cfg is not None else read_settings()
    custom = (cfg.get("SERVER_KEY") or "").strip()
    if custom:
        _key, pk, _kind, _err = parse_key(custom)
        if pk:
            return pk
    return read_text(os.path.join(data_dir(), "id_ed25519.pub")).strip()


def running_public_key():
    """hbbs 进程实际在用的公钥：从命令行 -k 推导，没有则用数据目录里的 id_ed25519.pub。"""
    pid = pid_of("hbbs")
    if not pid:
        return ""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            args = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
    except OSError:
        return ""
    for i, arg in enumerate(args):
        if arg in ("-k", "--key") and i + 1 < len(args):
            _k, pk, _kind, _err = parse_key(args[i + 1])
            return pk
    return read_text(os.path.join(data_dir(), "id_ed25519.pub")).strip()


def effective_public_key(cfg=None):
    """优先返回正在运行的服务实际生效的 Key，读不到再退回配置里的 Key。"""
    return running_public_key() or public_key(cfg)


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


def peer_ip(info):
    """hbbs 在 info 里记录客户端来源地址，形如 {"ip":"::ffff:192.168.5.5"}。"""
    try:
        data = json.loads(info) if isinstance(info, str) else (info or {})
        ip = str((data or {}).get("ip") or "").strip()
    except Exception:
        return ""
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    return ip


def list_peers(limit=300):
    path = os.path.join(data_dir(), "db_v2.sqlite3")
    if not os.path.exists(path):
        return []
    notes = read_peer_notes()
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
                raw_info = item.get("info")
                if isinstance(raw_info, (bytes, bytearray)):
                    raw_info = raw_info.decode("utf-8", "replace")
                    item["info"] = raw_info
                pid = str(item.get("id") or "")
                item["ip"] = peer_ip(raw_info)
                # 备注以管理页保存的为准，hbbs 的 note 字段一般不写
                item["note"] = notes.get(pid) or (item.get("note") or "")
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
    eff_key = effective_public_key(cfg)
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
        "key": eff_key,
        "hosts": hosts,
        "ports": port_list(cfg),
        "peers": peer_count(),
        "arch": os.uname().machine if hasattr(os, "uname") else "",
        "settings": {
            "PUBLIC_HOST": public_host,
            "RELAY_HOST": cfg.get("RELAY_HOST", ""),
            "ALWAYS_RELAY": cfg.get("ALWAYS_RELAY", "false") == "true",
            "IPV6_ENABLE": cfg.get("IPV6_ENABLE", "true") == "true",
            "SERVER_KEY_SET": bool((cfg.get("SERVER_KEY") or "").strip()),
            "SERVER_KEY_KIND": parse_key(cfg.get("SERVER_KEY"))[2] or "auto",
            "KEY_APPLIED": bool(eff_key) and eff_key == public_key(cfg),
            "HBBS_PORT": port_settings(cfg)[0],
            "HBBR_PORT": port_settings(cfg)[1],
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


def deferred_core_action(action):
    """异步执行核心服务操作；管理页进程不受影响，响应可以立即返回。"""
    time.sleep(0.3)
    cmd_main(action + "-core")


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


def tcp_probe(host, port, timeout=2.0):
    """逐个地址族探测 TCP 端口，IPv4/IPv6 任一可达即视为通过。"""
    started = time.time()
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return False, "DNS 解析失败：%s" % exc
    last = ""
    for family, socktype, proto, _canon, addr in infos:
        s = None
        try:
            s = socket.socket(family, socktype, proto)
            s.settimeout(timeout)
            s.connect(addr)
            return True, int((time.time() - started) * 1000)
        except OSError as exc:
            last = str(exc)
        finally:
            if s is not None:
                s.close()
    return False, last


def run_doctor(host, cfg=None):
    cfg = cfg if cfg is not None else read_settings()
    target = (host or "").strip().strip("[]")
    if not target:
        return {"ok": False, "message": "请填写要检测的地址", "lines": []}
    if not re.match(r"^[A-Za-z0-9.:\[\]_-]+$", target):
        return {"ok": False, "message": "地址格式不合法", "lines": []}

    hbbs, hbbr = port_settings(cfg)
    checks = [(hbbs - 1, "hbbs extra port for nat test"),
              (hbbs, "hbbs"),
              (hbbr, "hbbr tcp"),
              (hbbs + 2, "hbbs websocket"),
              (hbbr + 2, "hbbr websocket")]
    lines = ["Checking server: %s" % target, ""]
    ok_count = 0
    fail_count = 0
    for port, desc in checks:
        ok, detail = tcp_probe(target, port)
        if ok:
            ok_count += 1
            lines.append("TCP Port %s (%s): OK in %s ms" % (port, desc, detail))
        else:
            fail_count += 1
            lines.append("TCP Port %s (%s): ERROR%s" % (port, desc, (" - " + detail) if detail else ""))
    lines.append("")
    lines.append("提示：UDP %s 用于打洞，TCP 探测无法验证，请确认防火墙已放行。" % hbbs)
    if hbbs == DEFAULT_HBBS_PORT:
        lines.append("提示：21114 是 Pro 版控制台端口，开源版不需要，可忽略。")
    return {"ok": fail_count == 0 and ok_count > 0, "lines": lines,
            "ok_count": ok_count, "fail_count": fail_count,
            "message": "全部端口可达" if fail_count == 0 and ok_count else
                       ("%d 项可达，%d 项不可达" % (ok_count, fail_count))}


def generate_keypair():
    path = bin_path("rustdesk-utils")
    if not os.access(path, os.X_OK):
        return {"ok": False, "message": "找不到 rustdesk-utils，无法生成密钥对"}
    try:
        out = subprocess.run([path, "genkeypair"], capture_output=True, text=True, timeout=10)
        raw = (out.stdout or "") + (out.stderr or "")
    except Exception as exc:
        return {"ok": False, "message": str(exc)}
    pub, secret = "", ""
    for line in raw.splitlines():
        low = line.strip().lower()
        if low.startswith("public key:"):
            pub = line.split(":", 1)[1].strip()
        elif low.startswith("secret key:"):
            secret = line.split(":", 1)[1].strip()
    if not pub or not secret:
        return {"ok": False, "message": "解析密钥对失败：%s" % raw.strip()[:200]}
    return {"ok": True, "public_key": pub, "secret_key": secret,
            "message": "已生成新密钥对，请保存并重启后生效"}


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
            try:
                return self.send_json(status_payload())
            except Exception as exc:
                log_ui("状态组装失败: %r" % exc)
                return self.send_json({"error": "状态读取失败：%s" % exc}, 500)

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
        try:
            return self.route_post()
        except Exception as exc:
            log_ui("POST %s 异常: %r" % (self.path, exc))
            try:
                self.send_json({"ok": False, "message": "服务端异常：%s" % exc}, 500)
            except Exception:
                pass

    def route_post(self):
        path = self.route_path()
        if not self.is_admin():
            log_ui("POST %s 被拒绝：非管理员" % path)
            return self.send_json({"error": "需要 NAS 管理员权限"}, 403)

        if path == "/api/doctor":
            body = read_json_body(self)
            return self.send_json(run_doctor(body.get("host")))

        if path == "/api/keygen":
            return self.send_json(generate_keypair())

        if path == "/api/peer_note":
            body = read_json_body(self)
            pid = str(body.get("id") or "").strip()
            note = str(body.get("note") or "").strip()
            if not re.match(r"^[A-Za-z0-9_-]{1,64}$", pid):
                return self.send_json({"ok": False, "message": "设备 ID 不合法"}, 400)
            if len(note) > 60:
                return self.send_json({"ok": False, "message": "备注最长 60 个字符"}, 400)
            notes = read_peer_notes()
            if note:
                notes[pid] = note
            else:
                notes.pop(pid, None)
            try:
                write_peer_notes(notes)
            except Exception as exc:
                log_ui("备注写入失败: %r" % exc)
                return self.send_json({"ok": False, "message": "写入失败：%s" % exc}, 500)
            log_ui("设备备注已更新: id=%s note=%s" % (pid, note or "(清空)"))
            return self.send_json({"ok": True, "id": pid, "note": note,
                                   "message": "备注已保存" if note else "备注已清空"})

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
            if "SERVER_KEY" in body:
                raw_key = str(body.get("SERVER_KEY") or "").strip()
                key, _pk, _kind, err = parse_key(raw_key)
                if err:
                    return self.send_json({"ok": False, "message": "Key 不合法：%s" % err}, 400)
                cfg["SERVER_KEY"] = key
            for key, default in (("HBBS_PORT", DEFAULT_HBBS_PORT), ("HBBR_PORT", DEFAULT_HBBR_PORT)):
                if key in body:
                    val = str(body.get(key) or "").strip()
                    if not val:
                        cfg[key] = ""
                        continue
                    if not val.isdigit():
                        return self.send_json({"ok": False, "message": "%s 必须是数字" % key}, 400)
                    n = int(val)
                    if not (3 <= n <= 65533):
                        return self.send_json({"ok": False, "message": "%s 需在 3-65533 之间" % key}, 400)
                    cfg[key] = str(n)
            try:
                write_settings(cfg)
            except Exception as exc:
                log_ui("配置写入失败: %r" % exc)
                return self.send_json({"ok": False, "message": "写入失败：%s" % exc}, 500)
            log_ui("配置已保存: key=%s ports=%s/%s restart=%s" % (
                "set" if (cfg.get("SERVER_KEY") or "").strip() else "auto",
                cfg.get("HBBS_PORT") or DEFAULT_HBBS_PORT,
                cfg.get("HBBR_PORT") or DEFAULT_HBBR_PORT,
                body.get("restart") is True))
            restart = body.get("restart") is True
            msg = "配置已保存"
            if restart:
                # 异步只重启 hbbs/hbbr：管理页进程不受影响，响应也能立即返回，
                # 不会因网关超时或自我重启让前端误判「保存失败」。
                threading.Thread(target=deferred_core_action, args=("restart",), daemon=True).start()
                msg = "配置已保存，服务正在重启"
            # 回传保存后实际生效的公钥，前端据此与「生成的公钥」比对
            return self.send_json({"ok": True, "message": msg, "key": public_key(cfg)})

        if path == "/api/action":
            body = read_json_body(self)
            action = str(body.get("action") or "")
            if action in ("start", "stop", "restart"):
                threading.Thread(target=deferred_core_action, args=(action,), daemon=True).start()
                label = {"start": "启动", "stop": "停止", "restart": "重启"}[action]
                return self.send_json({"ok": True, "message": "服务正在%s" % label})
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
