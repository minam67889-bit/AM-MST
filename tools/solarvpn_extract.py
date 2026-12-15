#!/usr/bin/env python3
"""Turn Solar VPN config responses into v2ray-importable wireguard:// URIs.

Understands:
  * the app's Moshi shape: {wgInterface: {...}, wgPeer: {...}} (also nested in
    data/result/sessionConfigs), field names like privateKey/PublicKey/endpoint
  * classic INI-style WireGuard configs (Interface/Peer sections)

Output: one URI per config in the NekoBox/v2ray format

  wireguard://<PrivateKey>@<host>:<port>?address=<Address>&presharedkey=<Psk>
     &reserved=0,0,0&publickey=<Peer PublicKey>&dns=<DNS>&mtu=<Mtu>#<label>

Usage: solarvpn_extract.py <responses-dir-or-json> [--out uris.txt] [--json servers.json]
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import re
import sys

WG_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$")
INI_SECTION = re.compile(r"^\[(Interface|Peer)\]\s*$", re.I)
KV = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_-]*)\s*=\s*(.+?)\s*$")

FIELD_ALIASES = {
    "privatekey": ["privatekey", "private_key", "privateKey"],
    "publickey": ["publickey", "public_key", "publicKey"],
    "presharedkey": ["presharedkey", "preshared_key", "presharedKey", "psk"],
    "endpoint": ["endpoint", "Endpoint", "host"],
    "address": ["address", "Address", "addresses"],
    "dns": ["dns", "DNS"],
    "allowedips": ["allowedips", "allowed_ips", "allowIps", "AllowedIPs"],
    "mtu": ["mtu", "MTU"],
    "keepalive": ["persistentkeepalive", "persistentKeepalive", "persistent_keepalive",
                  "persistentKeepAlive"],
}


def deep_find(node, predicate, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from deep_find(value, predicate, f"{path}.{key}" if path else key)
        if predicate(node):
            yield path, node
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from deep_find(value, predicate, f"{path}[{i}]")


def pick(node: dict, kind: str):
    for alias in FIELD_ALIASES[kind]:
        for key, value in node.items():
            if key.lower() == alias.lower() and isinstance(value, str):
                return value
    return None


def is_wg_interface(node: dict) -> bool:
    keys = {k.lower() for k in node}
    return any(a.lower() in keys for a in FIELD_ALIASES["privatekey"]) and \
        any(a.lower() in keys for a in FIELD_ALIASES["address"])


def is_wg_peer(node: dict) -> bool:
    keys = {k.lower() for k in node}
    return any(a.lower() in keys for a in FIELD_ALIASES["publickey"]) and \
        any(a.lower() in keys for a in FIELD_ALIASES["endpoint"])


def pair_up(node: dict) -> list[tuple[dict, dict]]:
    """Return (interface, peer) pairs, preferring explicit wgInterface/wgPeer."""
    pairs = []
    for path, candidate in deep_find(node, lambda n: is_wg_interface(n)):
        iface = candidate
        peer = None
        parent_path = path.rsplit(".", 1)[0] if "." in path else ""
        for p2, cand2 in deep_find(node, lambda n: is_wg_peer(n)):
            if p2.startswith(parent_path) or parent_path.startswith(p2.rsplit(".", 1)[0]):
                peer = cand2
                break
        if peer is None:
            found = [c for _, c in deep_find(node, lambda n: is_wg_peer(n))]
            peer = found[0] if found else {}
        pairs.append((iface, peer))
    return pairs


def parse_ini(text: str) -> list[tuple[dict, dict]]:
    iface: dict = {}
    peer: dict = {}
    current = None
    for line in text.splitlines():
        section = INI_SECTION.match(line)
        if section:
            current = iface if section.group(1).lower() == "interface" else peer
            continue
        kv = KV.match(line)
        if kv and current is not None:
            current[kv.group(1).lower()] = kv.group(2)
    if iface.get("privatekey"):
        return [(iface, peer)]
    return []


def build_uri(label: str, iface: dict, peer: dict) -> str | None:
    private = pick(iface, "privatekey")
    pub = pick(peer, "publickey")
    endpoint = pick(peer, "endpoint") or pick(iface, "endpoint")
    if not (private and pub and endpoint):
        return None
    host, _, port = endpoint.rpartition(":")
    if not host:
        host, port = endpoint, "51820"
    address = pick(iface, "address") or "172.16.0.2/32"
    dns = pick(iface, "dns") or "1.1.1.1,1.0.0.1"
    psk = pick(peer, "presharedkey") or ""
    mtu = pick(iface, "mtu") or "1420"
    reserved = "0,0,0"
    label = re.sub(r"\s+", "_", label)[:60] or "solar"
    query = (f"?address={address.replace('/', '%2F').replace(',', '%2C')}"
             f"&presharedkey={psk}"
             f"&reserved=0%2C0%2C0"
             f"&publickey={pub}"
             f"&dns={dns.replace(',', '%2C')}"
             f"&mtu={mtu}")
    return f"wireguard://{private}@{host}:{port}{query}#{label}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--out", default="solarvpn-uris.txt")
    ap.add_argument("--json", default="solarvpn-servers.json")
    args = ap.parse_args()

    src = pathlib.Path(args.source)
    docs: list[tuple[str, dict]] = []
    if src.is_dir():
        paths = [p for p in sorted(src.rglob("*"))
                 if p.is_file() and p.stat().st_size <= 8 * 1024 * 1024]
    else:
        paths = [src]
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        harvested = harvest_text(path.stem, text)
        docs.extend(harvested)
        if path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            docs.extend(harvest_sqlite(path))

    uris: list[str] = []
    entries: list[dict] = []
    for name, doc in docs:
        if "_ini" in doc:
            iface, peer = doc["_ini"]
            pairs = [(iface, peer)]
        else:
            pairs = pair_up(doc)
        for index, (iface, peer) in enumerate(pairs):
            label = f"{name}-{index}" if len(pairs) > 1 else name
            uri = build_uri(label, iface, peer)
            entry = {
                "label": label,
                "interface": {k: v for k, v in iface.items() if isinstance(v, str)},
                "peer": {k: v for k, v in peer.items() if isinstance(v, str)},
                "uri": uri,
                "uri_valid_shape": bool(uri and WG_KEY_RE.match(uri.split("@")[0].split("//")[1])),
            }
            entries.append(entry)
            if uri:
                uris.append(uri)

    pathlib.Path(args.out).write_text("\n".join(uris) + ("\n" if uris else ""))
    pathlib.Path(args.json).write_text(json.dumps({"configs": entries}, indent=1))
    print(f"configs: {len(entries)}, uris: {len(uris)}")
    for uri in uris[:20]:
        print(uri)


def json_blobs(text: str) -> list[str]:
    """Return balanced {...} blobs that parse as JSON objects."""
    out: list[str] = []
    depth = 0
    start = -1
    for index, char in enumerate(text):
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                blob = text[start:index + 1]
                if 20 < len(blob) < 200_000 and '"{' not in blob[:4]:
                    try:
                        parsed = json.loads(blob)
                        if isinstance(parsed, dict):
                            out.append(blob)
                    except json.JSONDecodeError:
                        pass
                start = -1
    return out


def harvest_text(name: str, text: str) -> list[tuple[str, dict]]:
    docs: list[tuple[str, dict]] = []
    seen: set[str] = set()
    for index, blob in enumerate(json_blobs(text)):
        if blob in seen:
            continue
        seen.add(blob)
        parsed = json.loads(blob)
        docs.append((f"{name}-j{index}", parsed))
        body = parsed.get("body") if isinstance(parsed, dict) else None
        if isinstance(body, str) and body.strip().startswith("{"):
            try:
                docs.append((f"{name}-j{index}b", json.loads(body)))
            except json.JSONDecodeError:
                pass
    for line_no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if line.startswith("{") and line not in seen:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            body = record.get("body") if isinstance(record, dict) else None
            if isinstance(body, str) and body.strip().startswith("{"):
                try:
                    record = json.loads(body)
                except json.JSONDecodeError:
                    continue
            docs.append((f"{name}-L{line_no}", record))
    for iface, peer in parse_ini(text):
        docs.append((name, {"_ini": (iface, peer)}))
    return docs


def harvest_sqlite(path: pathlib.Path) -> list[tuple[str, dict]]:
    docs: list[tuple[str, dict]] = []
    try:
        import sqlite3
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        tables = [r[0] for r in conn.execute(
            "select name from sqlite_master where type='table'")]
        for table in tables:
            try:
                cursor = conn.execute(f'select * from "{table}"')
                columns = [d[0] for d in cursor.description]
                for row_no, row in enumerate(cursor.fetchall()):
                    for column, value in zip(columns, row):
                        if isinstance(value, str) and ("{" in value or "=" in value):
                            docs.extend(harvest_text(f"{path.name}:{table}.{column}:{row_no}",
                                                     value))
            except sqlite3.Error:
                continue
        conn.close()
    except Exception:  # noqa: BLE001 - not a database or locked
        pass
    return docs


if __name__ == "__main__":
    main()
