#!/usr/bin/env python3
"""Fetch a URL through an authenticated SOCKS5 endpoint exposed by a tunnel.

Usage: socks5_fetch.py <local-port> <user> <password> <url> <output>
Follows at most five HTTP redirects; intended for bounded CI diagnostics.
"""
from __future__ import annotations
import socket, ssl, struct, sys, urllib.parse

PORT, USER, PASSWORD = int(sys.argv[1]), sys.argv[2], sys.argv[3]
url, output = sys.argv[4], sys.argv[5]

def connect(host: str, port: int) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", PORT), timeout=30)
    s.settimeout(120)
    s.sendall(b"\x05\x02\x00\x02")
    if s.recv(2) != b"\x05\x02": raise RuntimeError("SOCKS auth method refused")
    u,p=USER.encode(),PASSWORD.encode()
    s.sendall(bytes([1,len(u)])+u+bytes([len(p)])+p)
    if s.recv(2) != b"\x01\x00": raise RuntimeError("SOCKS credentials rejected")
    hb=host.encode()
    s.sendall(b"\x05\x01\x00\x03"+bytes([len(hb)])+hb+struct.pack(">H",port))
    h=s.recv(4)
    if len(h)!=4 or h[1]!=0: raise RuntimeError(f"SOCKS connect rejected: {h.hex()}")
    atyp=h[3]; n={1:4,4:16}.get(atyp)
    if n: s.recv(n)
    elif atyp==3: s.recv(s.recv(1)[0])
    s.recv(2)
    return s

for redirect in range(6):
    u=urllib.parse.urlsplit(url)
    if u.scheme not in ("http","https"): raise SystemExit(f"unsupported URL scheme: {u.scheme}")
    host=u.hostname or ""
    port=u.port or (443 if u.scheme=="https" else 80)
    s=connect(host,port)
    if u.scheme=="https": s=ssl.create_default_context().wrap_socket(s,server_hostname=host)
    path=urllib.parse.urlunsplit(("","",u.path or "/",u.query,""))
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: Mozilla/5.0\r\nAccept: */*\r\nConnection: close\r\n\r\n".encode())
    f=s.makefile("rb")
    status=f.readline().decode("latin1").strip()
    headers={}
    while True:
        line=f.readline()
        if line in (b"\r\n",b"\n",b""): break
        k,_,v=line.decode("latin1").partition(":")
        headers[k.lower()]=v.strip()
    print(f"{host}: {status}; headers={headers}",flush=True)
    if status.split()[1] in ("301","302","303","307","308") and headers.get("location"):
        url=urllib.parse.urljoin(url,headers["location"]); s.close(); continue
    if not status.startswith("HTTP/") or status.split()[1]!="200":
        s.close(); raise SystemExit("download did not return HTTP 200")
    remaining=int(headers.get("content-length","0")) or None
    total=0
    with open(output,"wb") as out:
        while remaining is None or remaining>0:
            chunk=f.read(min(1024*1024,remaining) if remaining else 1024*1024)
            if not chunk: break
            out.write(chunk); total+=len(chunk)
            if remaining is not None: remaining-=len(chunk)
    s.close()
    print(f"saved {total} bytes to {output}",flush=True)
    if total==0: raise SystemExit("empty response body")
    raise SystemExit(0)
raise SystemExit("too many redirects")
