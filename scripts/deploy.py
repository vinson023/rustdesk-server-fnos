#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把应用包部署到飞牛设备（打包 -> 上传 -> 安装 -> 启动）。

依赖本机装有 OpenSSH 或 PuTTY。通过环境变量传参：

    export NAS_HOST=192.168.1.10
    export NAS_USER=root
    export NAS_PASS=your-password
    export NAS_HOSTKEY="$(ssh-keyscan -t ed25519 192.168.1.10 2>/dev/null | ssh-keygen -lf -)"  # 可选
    python scripts/deploy.py --arch x86

不设置 NAS_HOSTKEY 时：使用 plink 需要先手动连接一次以缓存主机指纹；
使用 OpenSSH 则依赖 `~/.ssh/known_hosts`（脚本带 accept-new，首次会自动记录）。

说明：飞牛应用中心对「同名同版本」的 install-fpk 不会覆盖已安装文件，
所以开发期采用「卸载 -> 安装」循环；用户数据在 @appdata 下会保留。
"""

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(BASE, "build")
DIST = os.path.join(BASE, "dist")
REMOTE_DIR = "/tmp/rdbuild"
ENV_FILE = "/tmp/rd.env"
FPK = "rustdesk-server.fpk"


def need(name, hint=""):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit("缺少环境变量 %s。%s" % (name, hint))
    return value


def ssh_client():
    """返回 (可执行文件, 是否 PuTTY) 的自适应 SSH 客户端。"""
    for exe, putty in ((os.environ.get("PLINK", ""), True),
                       ("plink", True), ("ssh", False)):
        if exe and shutil.which(exe):
            return exe, putty
    raise SystemExit("找不到 ssh 或 plink，请先安装 OpenSSH 客户端或 PuTTY")


def ssh_argv(exe, putty, host, user, pwd, hostkey):
    if putty:
        argv = [exe, "-ssh", "-batch", "-l", user, "-pw", pwd]
        if hostkey:
            argv += ["-hostkey", hostkey]
        return argv + [host]
    # OpenSSH 使用 BatchMode 免交互；密码依赖 ssh-agent / 公钥登录
    return [exe, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
            "%s@%s" % (user, host)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", choices=["x86", "arm"], default="x86")
    ap.add_argument("--no-start", action="store_true")
    args = ap.parse_args()

    host = need("NAS_HOST", "例如 export NAS_HOST=192.168.1.10")
    user = os.environ.get("NAS_USER", "root").strip() or "root"
    pwd = os.environ.get("NAS_PASS", "")
    hostkey = os.environ.get("NAS_HOSTKEY", "").strip()

    exe, putty = ssh_client()
    if putty and not pwd:
        raise SystemExit("使用 plink 时必须设置 NAS_PASS")
    ssh = ssh_argv(exe, putty, host, user, pwd, hostkey)

    subprocess.run([sys.executable, os.path.join(BASE, "scripts", "build.py"),
                    "--arch", args.arch], check=True)

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        tf.add(os.path.join(BUILD, args.arch), arcname=args.arch)
    payload = buf.getvalue()

    subprocess.run(ssh + [
        "rm -rf %s; mkdir -p %s && tar xzf - -C %s && cd %s/%s && chmod +x cmd/* && fnpack build --nosign"
        % (REMOTE_DIR, REMOTE_DIR, REMOTE_DIR, REMOTE_DIR, args.arch)
    ], input=payload, check=True)

    steps = [
        "printf 'wizard_public_host=\\nwizard_ipv6_enable=true\\nwizard_relay_host=\\n"
        "wizard_always_relay=false\\nwizard_hbbs_port=21116\\nwizard_hbbr_port=21117\\n"
        "wizard_key=\\n' > %s" % ENV_FILE,
        "appcenter-cli stop rustdesk-server >/dev/null 2>&1 || true",
        "appcenter-cli uninstall rustdesk-server >/dev/null 2>&1 || true",
        "sleep 1",
        "appcenter-cli install-fpk %s/%s/%s --env %s" % (REMOTE_DIR, args.arch, FPK, ENV_FILE),
    ]
    if not args.no_start:
        # 安装后应用中心可能已自动拉起；重复 start 报 10500 属正常，以实际进程为准
        steps.append("sleep 2; appcenter-cli start rustdesk-server >/dev/null 2>&1 || true")
    steps.append("sleep 6; echo '--- 运行状态 ---'; "
                 "ps -eo pid,user,comm | grep -E '[h]bbs|[h]bbr' || echo 'hbbs/hbbr 未运行'; "
                 "pgrep -f '[u]i_server.py' >/dev/null && echo 'ui_server 运行中' || echo 'ui_server 未运行'; "
                 "appcenter-cli list 2>/dev/null | grep rustdesk")
    subprocess.run(ssh + [" ; ".join(steps)], check=True)

    os.makedirs(DIST, exist_ok=True)
    local = os.path.join(DIST, "rustdesk-server-%s.fpk" % args.arch)
    remote = "%s/%s/%s" % (REMOTE_DIR, args.arch, FPK)
    if shutil.which("pscp") and putty:
        subprocess.run(["pscp", "-batch"] + (["-hostkey", hostkey] if hostkey else [])
                       + ["-pw", pwd, "%s@%s:%s" % (user, host, remote), local], check=True)
    else:
        subprocess.run(["scp", "-q", "%s@%s:%s" % (user, host, remote), local], check=True)

    print("产物 ->", local)
    return 0


if __name__ == "__main__":
    sys.exit(main())
