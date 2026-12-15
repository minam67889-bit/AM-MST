#!/usr/bin/env python3
"""Mine a decoded APK (or raw files) for WireGuard material and endpoints.

Finds:
  * base64 WireGuard keys (44 chars, standard or URL-safe) with context
  * IPv4 endpoints with ports, candidate DNS servers
  * panel/config URLs
  * wireguard/wg/peer/endpoint/dns keywords in smali/java/resources

Emits a JSON report (candidates grouped by kind) and, when a private key,
server public key and endpoint can be paired up, a `wireguard://` URI in the
v2ray/NekoBox import format.

Usage: solarvpn_hunt.py <dir> [--out report.json] [--uris uris.txt]
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import pathlib
import re
import sys

WG_KEY = re.compile(rb"\b[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=\b")
URL = re.compile(rb"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{4,120}")
IPPORT = re.compile(rb"\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b")
HOSTPORT = re.compile(rb"\b[a-z0-9][a-z0-9._-]{2,60}\.(?:com|net|org|xyz|cc|io|ir|co|info|cloud|app|dev|me)\b(?::\d{2,5})?")
KEYWORDS = (b"wireguard", b"wg-quick", b"preshared", b"endpoint", b"allowedips", b"persistent",
            b"privatekey", b"publickey", b"dns-server", b"dns_server", b"core.dns", b"v2ray",
            b"nekobox", b"nekoray", b"soar", b"solar")
SKIP_DIRS = {"original", "build", "res/mipmap", "res/drawable"}
TEXT_EXT = {".java", ".kt", ".smali", ".xml", ".json", ".txt", ".conf", ".yml", ".yaml",
            ".cfg", ".ini", ".properties", ".js", ".html", ".so", ".dex", ""}


def walk(root: pathlib.Path):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(rel.startswith(d) for d in SKIP_DIRS):
            continue
        if path.stat().st_size > 80 * 1024 * 1024:
            continue
        yield path


def is_key(value: bytes) -> bool:
    if len(value) != 44:
        return False
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        try:
            raw = base64.urlsafe_b64decode(value + b"==")
        except (binascii.Error, ValueError):
            return False
    return len(raw) == 32


def context(data: bytes, start: int, size: int = 60) -> str:
    lo = max(0, start - size)
    hi = min(len(data), start + size)
    return data[lo:hi].decode("utf-8", "replace").replace("\n", " ")[:160]


def scan(root: pathlib.Path) -> dict:
    report: dict = {
        "root": str(root),
        "files_scanned": 0,
        "wg_keys": [],
        "urls": [],
        "ip_endpoints": [],
        "hostnames": [],
        "keyword_hits": [],
    }
    seen_keys: dict[str, str] = {}
    seen_urls: set[str] = set()
    seen_ip: set[str] = set()
    seen_hosts: set[str] = set()
    for path in walk(root):
        report["files_scanned"] += 1
        rel = path.relative_to(root).as_posix()
        try:
            data = path.read_bytes()
        except OSError:
            continue
        for match in WG_KEY.finditer(data):
            value = match.group(0)
            if not is_key(value):
                continue
            key = value.decode()
            if key not in seen_keys:
                seen_keys[key] = rel
                report["wg_keys"].append({
                    "key": key,
                    "file": rel,
                    "context": context(data, match.start()),
                })
        for match in URL.finditer(data):
            url = match.group(0).decode()
            if url not in seen_urls:
                seen_urls.add(url)
                report["urls"].append({"url": url, "file": rel})
        for match in IPPORT.finditer(data):
            value = match.group(0).decode()
            if value not in seen_ip:
                seen_ip.add(value)
                report["ip_endpoints"].append({"endpoint": value, "file": rel,
                                               "context": context(data, match.start())})
        if path.suffix.lower() in TEXT_EXT or path.name.endswith(".smali"):
            for match in HOSTPORT.finditer(data):
                value = match.group(0).decode()
                if value not in seen_hosts:
                    seen_hosts.add(value)
                    report["hostnames"].append({"host": value, "file": rel})
            low = data.lower()
            for word in KEYWORDS:
                for m in re.finditer(re.escape(word), low):
                    if len(report["keyword_hits"]) > 3000:
                        break
                    report["keyword_hits"].append({
                        "file": rel,
                        "keyword": word.decode(),
                        "context": context(data, m.start(), 80),
                    })
                    break  # one hit per file per keyword
    return report


def build_uri(label: str, private: str, endpoint: str, peer_pub: str,
              address: str = "172.16.0.2/32", psk: str = "",
              reserved: str = "0,0,0", dns: str = "1.1.1.1,1.0.0.1",
              mtu: int = 1420) -> str:
    host, _, port = endpoint.rpartition(":")
    port = port or "443"
    query = (f"?address={address.replace('/', '%2F')}&presharedkey={psk}"
             f"&reserved={reserved.replace(',', '%2C')}&publickey={peer_pub}"
             f"&dns={dns.replace(',', '%2C')}&mtu={mtu}")
    return f"wireguard://{private}@{host}:{port}{query}#{label}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--out", default="solarvpn-hunt.json")
    ap.add_argument("--uris", default="solarvpn-uris.txt")
    ap.add_argument("--summary", default="")
    args = ap.parse_args()

    report = scan(pathlib.Path(args.root))
    pathlib.Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    summary = [
        f"files scanned: {report['files_scanned']}",
        f"wg-key-shaped strings: {len(report['wg_keys'])}",
        f"urls: {len(report['urls'])}",
        f"ip:port: {len(report['ip_endpoints'])}",
        f"hostnames: {len(report['hostnames'])}",
        f"keyword files: {len(report['keyword_hits'])}",
    ]
    print("\n".join(summary))

    uris: list[str] = []
    pathlib.Path(args.uris).write_text("\n".join(uris) + ("\n" if uris else ""))
    if uris:
        print("wireguard uris:")
        print("\n".join(uris))

    if args.summary:
        lines = ["### keys"]
        for k in report["wg_keys"][:60]:
            lines.append(f"  {k['key']} | {k['file']} | {k['context'][:90]}")
        lines.append("### urls")
        for u in report["urls"][:60]:
            lines.append(f"  {u['url']} | {u['file']}")
        lines.append("### ip endpoints")
        for e in report["ip_endpoints"][:80]:
            lines.append(f"  {e['endpoint']} | {e['file']} | {e['context'][:70]}")
        lines.append("### hostnames")
        for h in report["hostnames"][:80]:
            lines.append(f"  {h['host']} | {h['file']}")
        lines.append("### keyword files")
        seen: set[str] = set()
        for k in report["keyword_hits"]:
            if k["file"] in seen:
                continue
            seen.add(k["file"])
            lines.append(f"  {k['keyword']} | {k['file']} | {k['context'][:100]}")
            if len(seen) > 80:
                break
        pathlib.Path(args.summary).write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
