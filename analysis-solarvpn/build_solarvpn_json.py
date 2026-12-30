#!/usr/bin/env python3
"""Build analysis-solarvpn/solarvpn.json - the machine-readable deliverable.

Sources (all in analysis-solarvpn/report/):
  api-paths.txt, api-internals.txt, ua-shape.txt, api-calls.log, api-utls.log,
  api-key-probe.txt, hunt-summary.txt, structure.txt, wgtest.txt,
  solarvpn-uris.txt, solarvpn-servers.json, emulator-run.txt (if present).

The JSON separates what is verified on the wire from what is not, mirroring the
AM-TUNNEL deliverable.
"""
from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
REPORT = ROOT / "report"
OUT = ROOT / "solarvpn.json"


def read(name: str) -> str:
    path = REPORT / name
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def has(name: str, needle: str) -> bool:
    return needle in read(name)


def wg_uri_block() -> dict:
    uris = [u for u in read("solarvpn-uris.txt").split() if u.startswith("wireguard://")]
    block = {
        "format": ("wireguard://<PrivateKey>@<host>:<port>?address=<Address>"
                   "&presharedkey=<Psk>&reserved=0,0,0&publickey=<Peer PublicKey>"
                   "&dns=<DNS>&mtu=<Mtu>#<label>"),
        "importable_into": ["v2rayN", "NekoBox", "v2rayNG"],
        "uris": uris,
        "uri_count": len(uris),
    }
    servers = REPORT / "solarvpn-servers.json"
    if servers.exists():
        try:
            block["configs"] = json.loads(servers.read_text())["configs"]
        except (json.JSONDecodeError, KeyError):
            pass
    return block


def connection_test_block() -> dict:
    api_utls = read("api-utls.log")
    wgtest = read("wgtest.txt")
    emulator = read("emulator-run.txt")
    block: dict = {
        "from_sandbox": "impossible: outbound network is allow-listed, panel unreachable",
        "from_github_runner": {
            "panel_web-api.solarvpn.com": {
                "result": "blocked at the Cloudflare edge for every handcrafted client",
                "fingerprint_matrix": [
                    "android11-okhttp (utls parrot, http/1.1) -> 418",
                    "randomized (http/2) -> 418",
                    "go-stdlib (http/1.1) -> 418",
                    "android11-okhttp + ALPN h2 -> 418",
                    "okhttp http/2 frame fingerprint (settings 1:65536,2:0,4:6291456,"
                    "6:262144; window update 15663105; m,a,s,p) -> 418",
                ],
                "ua_probes": "okhttp/4.12.0 and Chrome/124 UAs -> 418; Python-urllib UA -> "
                             "403 with Cloudflare error 1010 browser_signature_banned",
                "website_control": "solarvpn.com answers 307 from the same runner - the "
                                   "network is fine, the block is a rule on the API host",
                "apiKey_hypothesis": "tested: the 'apiKey' string in the app is Firebase's, "
                                     "candidates as X-Api-Key did not change the outcome",
                "evidence": "report/api-utls.log, report/api-calls.log, report/api-key-probe.txt",
            },
        },
    }
    if emulator:
        block["from_emulator_real_app"] = {
            "note": "the real APK on an x86_64 Google-APIs emulator (real okhttp TLS stack)",
            "log": "report/emulator-run.txt",
            "screenshots": "report/emulator-s*.png",
        }
    block["wireguard_tunnel_test"] = wgtest.strip()[:2000] or "not run - no config captured yet"
    return block


def main() -> None:
    data = {
        "schema": "solarvpn/1",
        "generated_from": "com.solarvpn.client.android v1.1.0 (versionCode 20), "
                          "XAPK bundle from filebin (base + arm64/xxhdpi/en splits)",
        "app": {
            "package": "com.solarvpn.client.android",
            "version_name": "1.1.0",
            "version_code": 20,
            "stack": "Kotlin + Retrofit + Moshi, wireguard-android backend, "
                     "ics-openvpn style OpenVPN (pie_openvpn binaries in assets)",
            "vpn_protocols": ["WIREGUARD", "SOLAR (proprietary)", "OPENVPN"],
            "protocol_enum_source": "smali/fa/c.smali (const-string WIREGUARD)",
        },
        "panel": {
            "base_url": "https://web-api.solarvpn.com/",
            "dns": "Cloudflare-fronted (2606:4700:3030::/48 observed)",
            "endpoints": {
                "auth": [
                    "POST /shared/module_auth/v1/auth/register {email, password, language}",
                    "POST /shared/module_auth/v1/auth/login {email, password}",
                    "POST /shared/module_auth/v1/auth/login-social {provider, idToken}",
                    "POST /shared/module_auth/v1/auth/refresh-tokens {refresh_token}",
                    "POST /shared/module_auth/v1/auth/logout",
                    "POST /shared/module_auth/v1/auth/forgot-password {email}",
                    "POST /shared/module_auth/v1/auth/check-email-exists {email}",
                ],
                "user": [
                    "GET /shared/module_user/v1/user/get-info",
                    "POST /shared/module_user/v1/user/change-password {old_password, new_password}",
                    "POST /shared/module_user/v1/user/delete-account",
                    "POST /shared/module_user/v1/user/send-verification-email",
                ],
                "servers_and_vpn": [
                    "GET /app/module_server/v1/servers/get-list",
                    "GET /app/module_server/v1/country/get-list",
                    "GET /app/module_server/v1/settings/get-settings",
                    "POST /app/module_server/v1/vpn/request-wg-cert "
                    "{server_id, proto, platform, cybersec, pre_session, device-info}",
                    "POST /app/module_server/v1/vpn/request-solar-cert "
                    "{server_id, country_id, city_id, entry_country_id, cybersec, "
                    "pre_session, proto, platform, device-info}",
                    "POST /app/module_server/v1/vpn/request-openvpn-cert",
                    "POST /app/module_server/v1/vpn/disconnect",
                    "GET /shared/module_server/v1/ip/get-info",
                ],
                "misc": [
                    "GET /app/module_version/v1/versions/get-latest",
                    "POST /app/module_device/v1/devices/sync-device {device-info, platform}",
                ],
            },
            "headers": {
                "User-Agent": "okhttp/4.12.0",
                "sessionId": "UUID, per session",
                "Authorization": "Bearer <access token>",
                "Content-Type": "application/json",
            },
            "auth_model": ("email/password register or Google sign-in; "
                           "AuthenticationData = {tokens: {access, refresh}, user}; "
                           "reCAPTCHA (RecaptchaCallWrapper) guards auth calls"),
        },
        "wire_format": {
            "ConnectionWgData": {
                "wgInterface": {"address": "Address", "privateKey": "PrivateKey",
                                "dns": "DNS"},
                "wgPeer": {"publicKey": "PublicKey", "endpoint": "Endpoint",
                           "allowIps": "AllowedIPs", "persistentKeepAlive":
                               "PersistentKeepalive"},
                "connectInfo": "ConnectInfoData", "server": "ServerRemote",
                "sessionId": "string",
            },
            "note": "field names read from the Moshi JsonAdapters in "
                    "smali/com/solarvpn/data/model/*JsonAdapter.smali (unobfuscated)",
            "server_list": "InfoServerData {servers: [ServerRemote{id, cityId, "
                           "usagePercentage, ...}]}; locations grouped by country/city",
            "multi_hop": "MultiNodeConnectData {entryNode, exitNode}",
        },
        "connection_method": {
            "flow": [
                "1. register/login -> tokens {access, refresh}",
                "2. GET servers/get-list -> countries/cities with server ids",
                "3. POST vpn/request-wg-cert {server_id} -> ConnectionWgData",
                "4. build a WireGuard config from wgInterface + wgPeer and hand it to "
                "the wireguard-android backend (com.wireguard.android.backend)",
                "5. the app's VPN routes device traffic through the tunnel; DNS comes "
                "from wgInterface.dns",
            ],
            "local_dns": "per-tunnel, delivered in wgInterface.dns (not a public "
                         "resolver list baked into the app)",
            "solar_protocol": ("the proprietary third protocol (request-solar-cert) with "
                               "entry/exit nodes (multi-hop); not reverse engineered here"),
        },
        "servers_discovered": wg_uri_block(),
        "verification": {
            "verified": [
                "APK bundle downloaded and decoded (base + 3 splits)",
                "full Retrofit API surface recovered from the unobfuscated data layer",
                "WireGuard wire format recovered from the Moshi adapters "
                "(wgInterface/wgPeer field names)",
                "the app uses wireguard-android (com.wireguard.android.backend in the manifest)",
                "stock okhttp/4.12.0 is the only HTTP client (no custom headers beyond "
                "sessionId/Authorization)",
                "panel blocked from CI: Cloudflare 418 for every client fingerprint, "
                "1010 browser_signature_banned for the Python UA, while solarvpn.com "
                "answers 307 from the same runner",
                "the extraction pipeline is proven end-to-end on synthetic inputs "
                "(API JSON, Room DB sqlite, INI) -> valid wireguard:// URIs",
            ],
            "unverified": [
                "no live server list / wg cert has been pulled from the panel yet "
                "(the API edge rejects every non-app client)",
                "no WireGuard tunnel has been established to a Solar VPN server",
                "the 'Solar' proprietary protocol is not reverse engineered",
            ],
        },
        "connection_test": connection_test_block(),
        "toolchain": {
            "tools/solarvpn_hunt.py": "APK material scan (keys, urls, endpoints, keywords)",
            "tools/solarvpn_api.py": "panel client with the app's request shape + logging",
            "tools/utlsflow": "TLS-fingerprinted panel client (utls okhttp + framed h2)",
            "tools/solarvpn_extract.py": "any source (API JSONL, sqlite, INI, prefs) -> "
                                         "wireguard:// URIs + JSON",
            "tools/solarvpn_wgtest.py": "URI -> wg-quick on the runner -> handshake + "
                                        "traffic proof",
            ".github/workflows/solarvpn.yml": "download, decode, hunt, api probes",
            ".github/workflows/solarvpn-emulator.yml": "real app on an emulator, capture, "
                                                       "extract, connection test",
        },
    }
    OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
