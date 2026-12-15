#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""组装 fnOS 应用包目录（x86_64 + arm64 + armv7 单一安装包）。

    python scripts/build.py           # 生成 build/all
    python scripts/build.py --pack    # 组装后若本机有 fnpack 则顺便打包

产物：build/all/（fnpack 工程目录，manifest platform=all），fnpack build 后得到 rustdesk-server.fpk。
"""

import argparse
import os
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(BASE, "pkg")
VENDOR = os.path.join(BASE, "vendor")
BUILD = os.path.join(BASE, "build")
DIST = os.path.join(BASE, "dist")

# 单一安装包：manifest platform=all，内含 x86_64 / arm64 / armv7 三套二进制，运行时按 uname -m 选择
TARGET = "all"
PLATFORM = "all"
ARCH_DIRS = ["amd64", "arm64", "armv7"]

EXEC_FILES = ("cmd/main", "cmd/install_init", "cmd/install_callback", "cmd/upgrade_init",
              "cmd/upgrade_callback", "cmd/uninstall_init", "cmd/uninstall_callback",
              "cmd/config_init", "cmd/config_callback")


def ensure_exec(root):
    for rel in EXEC_FILES:
        path = os.path.join(root, rel)
        if os.path.exists(path):
            os.chmod(path, 0o755)
    for dirpath, _dirs, files in os.walk(os.path.join(root, "app", "server", "bin")):
        for f in files:
            os.chmod(os.path.join(dirpath, f), 0o755)


def rewrite_manifest(root, platform):
    path = os.path.join(root, "manifest")
    with open(path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()
    out = []
    for line in lines:
        if line.strip().startswith("platform") and "=" in line:
            out.append("platform              = %s" % platform)
        else:
            out.append(line)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")


def assemble(target):
    root = os.path.join(BUILD, target)
    if os.path.isdir(root):
        shutil.rmtree(root)
    shutil.copytree(PKG, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    bin_root = os.path.join(root, "app", "server", "bin")
    if os.path.isdir(bin_root):
        shutil.rmtree(bin_root)
    for arch in ARCH_DIRS:
        src = os.path.join(VENDOR, arch)
        if not os.path.isdir(src):
            raise SystemExit("缺少 vendor/%s，请先运行 scripts/fetch_bins.py" % arch)
        dst = os.path.join(bin_root, arch)
        os.makedirs(dst)
        for name in ("hbbs", "hbbr", "rustdesk-utils"):
            s = os.path.join(src, name)
            if not os.path.exists(s):
                raise SystemExit("vendor/%s 缺少 %s" % (arch, name))
            shutil.copy2(s, os.path.join(dst, name))

    rewrite_manifest(root, PLATFORM)
    ensure_exec(root)

    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            total += os.path.getsize(os.path.join(dirpath, f))
    print("组装完成 %-4s -> %s  (%.1f MB, 二进制架构: %s)"
          % (target, root, total / 1048576.0, ", ".join(ARCH_DIRS)))
    return root


def pack(root):
    fnpack = shutil.which("fnpack")
    if not fnpack:
        print("  跳过打包：本机没有 fnpack（可在飞牛设备上执行 fnpack build --directory %s）" % root)
        return None
    os.makedirs(DIST, exist_ok=True)
    subprocess.run([fnpack, "build", "--directory", root], check=True, cwd=root)
    for f in os.listdir(root):
        if f.endswith(".fpk"):
            dst = os.path.join(DIST, f)
            shutil.move(os.path.join(root, f), dst)
            print("  打包完成 -> dist/%s" % f)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", action="store_true", help="组装后调用 fnpack 打包")
    args = ap.parse_args()

    root = assemble(TARGET)
    if args.pack:
        pack(root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
