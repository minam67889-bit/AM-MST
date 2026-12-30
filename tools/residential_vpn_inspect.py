#!/usr/bin/env python3
"""Inventory public protocol/config markers in a decoded Android app.

Sensitive values (keys, tokens, passwords) are never emitted. This is a static
triage tool: findings are leads that must be confirmed against app behavior.
"""
from __future__ import annotations
import argparse, json, pathlib, re, subprocess

URL_RE = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", re.I)
DOMAIN_RE = re.compile(r"(?<![A-Za-z0-9.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}(?![A-Za-z0-9.-])")
IPPORT_RE = re.compile(r"(?<!\d)(?:(?:\d{1,3}\.){3}\d{1,3}|\[[0-9a-f:]+\]):\d{1,5}(?!\d)", re.I)
PATH_RE = re.compile(r"(?<![\w])/(?:api|v\d|auth|config|server|vpn|proxy|node|location|subscription|client|connect|region|country|device)[A-Za-z0-9_./{}?=&%-]*", re.I)
PROTO_RE = re.compile(r"wireguard|openvpn|shadowsocks|trojan|vless|vmess|hysteria2?|tuic|socks5?|http-connect|ssh-tunnel|residential|proxy", re.I)
COMMON_TLDS = {"com","net","org","io","dev","app","co","info","me","ai","tech","vpn","cloud","uk","de","us","ca","fr","jp","xyz"}
SENSITIVE = re.compile(r"(?:private.?key|secret|token|password|passwd|credential|authorization|api.?key|access.?key|refresh.?token|wg.?key)", re.I)


def strings(path: pathlib.Path) -> str:
    try:
        out = subprocess.run(["strings", "-a", "-n", "5", str(path)], capture_output=True, text=True, timeout=30)
        return out.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def main() -> None:
    ap=argparse.ArgumentParser()
    ap.add_argument("root", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    args=ap.parse_args()
    root=args.root
    hit_keys=("urls","domains","ip_ports","api_paths","protocol_markers")
    hits={k:set() for k in hit_keys}
    by_file={}
    sensitive_files=[]
    files=[p for p in root.rglob("*") if p.is_file() and p.stat().st_size <= 30*1024*1024]
    for p in files:
        data=strings(p)
        rel=p.relative_to(root).as_posix()
        if SENSITIVE.search(data) and any(x in data.lower() for x in ("privatekey", "access_token", "refresh_token", "password", "authorization")):
            sensitive_files.append({"path":rel,"finding":"contains credential-like field names (values intentionally suppressed)"})
        for line in data.splitlines():
            for pat,key in ((URL_RE,"urls"),(DOMAIN_RE,"domains"),(IPPORT_RE,"ip_ports"),(PATH_RE,"api_paths"),(PROTO_RE,"protocol_markers")):
                for value in pat.findall(line):
                    value=value.rstrip(".,;:)")
                    # Never publish URL query values or fragments: mobile clients
                    # sometimes embed short-lived credentials in deep links.
                    if key=="urls":
                        from urllib.parse import urlsplit, urlunsplit
                        u=urlsplit(value)
                        value=urlunsplit((u.scheme,u.netloc,u.path,"[redacted]" if u.query else "", ""))
                    elif key=="api_paths":
                        value=value.split("?",1)[0].split("#",1)[0]
                    if key=="domains":
                        tld=value.rsplit(".",1)[-1].lower()
                        if tld not in COMMON_TLDS or value.lower() in {"android.com","google.com","example.com","w3.org","schemas.android.com","xml.org","apache.org","kotlinlang.org"}:
                            continue
                    if key=="api_paths" and value.lower().startswith("/api."):
                        continue
                    hits[key].add(value)
                    if key!="protocol_markers":
                        by_file.setdefault(rel,{}).setdefault(key,set()).add(value)
    by_file={p:{k:sorted(v)[:100] for k,v in finding.items()} for p,finding in by_file.items() if any(finding.values())}
    report={"format":"residential-vpn-static-triage/1","source":"decoded Android APK", "files_scanned":len(files),"sensitive_values":"not emitted", "candidate_findings":{k:sorted(v)[:2000] for k,v in hits.items()},"findings_by_file":by_file,"credential_bearing_files":sensitive_files}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
    print(f"scanned {len(files)} files; urls={len(hits['urls'])}, domains={len(hits['domains'])}, endpoints={len(hits['api_paths'])}, ip:ports={len(hits['ip_ports'])}, credential-field files={len(sensitive_files)}")

if __name__=="__main__": main()
