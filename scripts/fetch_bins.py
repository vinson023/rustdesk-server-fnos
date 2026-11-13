"""下载 RustDesk Server 官方发行版二进制到 vendor/ 目录。

用法：
    python scripts/fetch_bins.py            # 下载 amd64 + arm64 + armv7
    python scripts/fetch_bins.py --arch amd64
"""
import argparse
import hashlib
import io
import os
import sys
import urllib.request
import zipfile

VERSION = "1.1.16"
REPO = "https://github.com/rustdesk/rustdesk-server/releases/download/%s" % VERSION

ASSETS = {
    "amd64": ("rustdesk-server-linux-amd64.zip", "amd64"),
    "arm64": ("rustdesk-server-linux-arm64v8.zip", "arm64v8"),
    "armv7": ("rustdesk-server-linux-armv7.zip", "armv7"),
    "i386": ("rustdesk-server-linux-i386.zip", "i386"),
}
TOOLS = ("hbbs", "hbbr", "rustdesk-utils")

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(BASE, "vendor")


def fetch(arch):
    name, inner = ASSETS[arch]
    url = "%s/%s" % (REPO, name)
    dest = os.path.join(VENDOR, arch)
    os.makedirs(dest, exist_ok=True)
    print("下载 %s" % url)
    with urllib.request.urlopen(url, timeout=180) as resp:
        blob = resp.read()
    print("  %.1f MB" % (len(blob) / 1048576.0))
    zf = zipfile.ZipFile(io.BytesIO(blob))
    written = []
    for member in zf.namelist():
        base = os.path.basename(member)
        if base not in TOOLS:
            continue
        data = zf.read(member)
        path = os.path.join(dest, base)
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, 0o755)
        written.append((base, len(data), hashlib.sha256(data).hexdigest()))
    for base, size, digest in written:
        print("  %-16s %8d B  sha256=%s" % (base, size, digest[:16]))
    return written


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", action="append", choices=sorted(ASSETS))
    args = ap.parse_args()
    targets = args.arch or ["amd64", "arm64", "armv7"]
    for a in targets:
        fetch(a)
    print("完成 ->", VENDOR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
