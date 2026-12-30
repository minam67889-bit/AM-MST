#!/usr/bin/env python3
"""Connection-test a wireguard:// URI on a GitHub runner.

Writes a wg config from the URI, brings the interface up with wg-quick, then
waits for a real handshake (`wg show ... latest-handshakes`) and tries to carry
a request through the tunnel. Everything is time-bounded.

Usage: solarvpn_wgtest.py <uri-file-or-uri> [--wait 25] [--out wgtest.txt]
"""
from __future__ import annotations

import argparse
import pathlib
import re
import socket
import subprocess
import time
from urllib.parse import parse_qs, unquote, urlparse


def uri_to_conf(uri: str, listen_port: int = 0) -> str:
    parsed = urlparse(uri)
    private = unquote(parsed.username or "")
    host = parsed.hostname or ""
    port = parsed.port or 51820
    query = parse_qs(parsed.query, keep_blank_values=True)

    def get(key: str, default: str = "") -> str:
        return query.get(key, [default])[0]

    address = unquote(get("address", "172.16.0.2/32")).replace(",", ", ")
    dns = unquote(get("dns", "1.1.1.1")).replace(",", ", ")
    pub = unquote(get("publickey"))
    psk = unquote(get("presharedkey"))
    mtu = get("mtu", "1420")
    lines = ["[Interface]", f"PrivateKey = {private}", f"Address = {address}",
             f"DNS = {dns}", f"MTU = {mtu}"]
    if listen_port:
        lines.append(f"ListenPort = {listen_port}")
    lines += ["", "[Peer]", f"PublicKey = {pub}"]
    if psk:
        lines.append(f"PresharedKey = {psk}")
    lines += ["AllowedIPs = 0.0.0.0/0, ::/0", f"Endpoint = {host}:{port}",
              "PersistentKeepalive = 25"]
    return "\n".join(lines) + "\n"


def run(cmd: list[str], timeout: int = 30) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("uri")
    ap.add_argument("--wait", type=float, default=25.0)
    ap.add_argument("--out", default="wgtest.txt")
    ap.add_argument("--iface", default="wgtest0")
    args = ap.parse_args()

    source = args.uri
    if pathlib.Path(source).exists():
        uris = [u for u in pathlib.Path(source).read_text().split() if u.startswith("wireguard://")]
    else:
        uris = [source.strip()]
    if not uris:
        print("no wireguard:// uri")
        return

    log: list[str] = []
    results = []
    for uri in uris[:5]:
        label = uri.split("#")[-1]
        log.append(f"=== {label}")
        conf = uri_to_conf(uri)
        conf_path = pathlib.Path(f"/tmp/{args.iface}.conf")
        conf_path.write_text(re.sub(r"PrivateKey = \S+", "PrivateKey = <redacted>", conf))
        log.append(conf_path.read_text())
        # write the real conf (with key) via sudo tee
        proc = subprocess.run(["sudo", "tee", f"/etc/wireguard/{args.iface}.conf"],
                              input=conf, capture_output=True, text=True)
        log.append(f"tee rc={proc.returncode}")
        up = run(["sudo", "wg-quick", "up", args.iface], timeout=45)
        log.append("wg-quick up: " + up.strip()[:300])
        handshake = ""
        deadline = time.time() + args.wait
        while time.time() < deadline:
            show = run(["sudo", "wg", "show", args.iface, "latest-handshakes"])
            log.append("handshakes: " + show.strip()[:200])
            match = re.search(r"(\d{10})", show)
            if match and int(match.group(1)) > 0:
                handshake = match.group(1)
                break
            time.sleep(3)
        routed = ""
        if handshake:
            ping = run(["ping", "-c", "2", "-W", "3", "-I", args.iface, "1.1.1.1"], timeout=15)
            log.append("ping via tunnel: " + ping.strip()[:200])
            routed = "icmp-ok" if " 0% packet loss" in ping else "icmp-failed"
            curl = run(["curl", "-sS", "-m", "12", "--interface", args.iface,
                        "https://ipinfo.io/json"], timeout=20)
            log.append("http via tunnel: " + curl.strip()[:300])
            if '"ip"' in curl:
                routed = routed + ", http-ok " + curl.strip()[:120]
        run(["sudo", "wg-quick", "down", args.iface], timeout=30)
        run(["sudo", "rm", "-f", f"/etc/wireguard/{args.iface}.conf"], timeout=10)
        verdict = "HANDSHAKE OK" if handshake else "no handshake"
        log.append(f"VERDICT {label}: {verdict} {routed}")
        results.append((label, verdict, routed))
        log.append("")

    log.append("=== summary")
    for label, verdict, routed in results:
        log.append(f"  {label}: {verdict} {routed}")
    text = "\n".join(log) + "\n"
    pathlib.Path(args.out).write_text(text)
    print(text)


if __name__ == "__main__":
    main()
