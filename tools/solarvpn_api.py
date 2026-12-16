#!/usr/bin/env python3
"""Talk to Solar VPN's panel the way the app does, and log everything.

The app (com.solarvpn.client.android v20) uses:
  POST /shared/module_auth/v1/auth/register        {email, password, language, ...}
  POST /shared/module_auth/v1/auth/login           {email, password, ...}
  GET  /app/module_server/v1/servers/get-list
  POST /app/module_server/v1/vpn/request-wg-cert   {server_id, ...}
  GET  /app/module_server/v1/settings/get-settings
  GET  /app/module_version/v1/versions/get-latest

Every request/response (status, headers, body) is appended to the log so the
exact gate in front of each endpoint is visible.

Usage: solarvpn_api.py --out api-calls.log [--register a@b.c:pass1234] [--probe-only]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import time
import urllib.error
import urllib.request
import uuid

BASE = "https://web-api.solarvpn.com"
UA_OKHTTP = "okhttp/4.12.0"
UA_ANDROID = "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124 Mobile Safari/537.36"


def call(log: list[str], method: str, path: str, headers: dict, body: dict | None = None,
         timeout: float = 25.0) -> dict:
    url = f"{BASE}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    started = time.time()
    record: dict = {"method": method, "url": url, "request_headers": headers,
                    "request_body": body}
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(200_000)
            record.update({"status": resp.status,
                           "response_headers": dict(resp.headers),
                           "body": raw.decode("utf-8", "replace")})
    except urllib.error.HTTPError as exc:
        raw = exc.read(200_000)
        record.update({"status": exc.code,
                       "response_headers": dict(exc.headers or {}),
                       "body": raw.decode("utf-8", "replace")})
    except Exception as exc:  # noqa: BLE001
        record.update({"status": None, "error": f"{type(exc).__name__}: {exc}"})
    record["seconds"] = round(time.time() - started, 2)
    log.append(json.dumps(record, ensure_ascii=False))
    return record


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="api-calls.log")
    ap.add_argument("--register", default="", help="email:password to register")
    ap.add_argument("--probe-only", action="store_true")
    args = ap.parse_args()

    log: list[str] = []
    session_id = str(uuid.uuid4())
    header_sets = {
        "bare": {"Accept": "application/json"},
        "okhttp": {"Accept": "application/json", "Content-Type": "application/json",
                   "User-Agent": UA_OKHTTP},
        "okhttp+session": {"Accept": "application/json", "Content-Type": "application/json",
                           "User-Agent": UA_OKHTTP, "sessionId": session_id},
        "browser": {"Accept": "application/json", "Content-Type": "application/json",
                    "User-Agent": UA_ANDROID, "sessionId": session_id},
    }

    # 1. which header set passes the front door? (GET is cheapest)
    winners: list[str] = []
    for label, headers in header_sets.items():
        record = call(log, "GET", "/app/module_version/v1/versions/get-latest", headers)
        status = record.get("status")
        log.append(f"# front door with {label!r}: status={status}")
        if status and status != 418:
            winners.append(label)

    if args.probe_only:
        # also probe the interesting endpoints with the best header set
        headers = header_sets[winners[-1]] if winners else header_sets["okhttp+session"]
        for path in ("/app/module_server/v1/servers/get-list",
                     "/app/module_server/v1/country/get-list",
                     "/app/module_server/v1/settings/get-settings",
                     "/app/module_server/v1/ip/get-info"):
            call(log, "GET", path, headers)
        pathlib.Path(args.out).write_text("\n".join(log) + "\n", encoding="utf-8")
        print("\n".join(log))
        return

    headers = header_sets["okhttp+session"]

    # 2. register (the app sends language + version info too)
    tokens: dict = {}
    if args.register:
        email, _, password = args.register.partition(":")
        record = call(log, "POST", "/shared/module_auth/v1/auth/register", headers, {
            "email": email, "password": password, "language": "en",
        })
        log.append(f"# register status={record.get('status')}")
        body = record.get("body") or ""
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = {}
        tokens = extract_tokens(payload)

    # 3. server list + wg certs
    auth = dict(headers)
    if tokens.get("access"):
        auth["Authorization"] = f"Bearer {tokens['access']}"
    servers = call(log, "GET", "/app/module_server/v1/servers/get-list", auth)
    pathlib.Path(args.out).write_text("\n".join(log) + "\n", encoding="utf-8")
    print(f"front door winners: {winners}")
    print(f"register tokens: {list(tokens)}")
    print(f"servers/get-list status: {servers.get('status')}")
    for line in log[-6:]:
        print(line[:400])


def extract_tokens(payload: dict) -> dict:
    out: dict = {}
    for key in ("accessToken", "access_token", "token", "idToken"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            out["access"] = value
            break
    inner = payload.get("data") or payload.get("result") or {}
    if isinstance(inner, dict):
        for key in ("accessToken", "access_token", "token"):
            value = inner.get(key)
            if isinstance(value, str) and value:
                out["access"] = value
                break
        for key in ("refreshToken", "refresh_token"):
            value = inner.get(key)
            if isinstance(value, str) and value:
                out["refresh"] = value
    return out


if __name__ == "__main__":
    main()
