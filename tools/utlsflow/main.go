// Command utlsflow talks to Solar VPN's panel behind Cloudflare's fingerprint
// wall. It tries several TLS ClientHello profiles (the app's own Android/okhttp
// one first), records which pass, then drives the full flow:
// probe -> register -> servers/get-list -> request-wg-cert (body variants).
// Responses go to --log as JSONL: {step, method, url, status, body}.
package main

import (
	"bufio"
	"crypto/tls"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/rand"
	"net"
	"net/http"
	"os"
	"strings"
	"time"

	utls "github.com/refraction-networking/utls"
	"golang.org/x/net/http2"
)

const base = "https://web-api.solarvpn.com"

var logf *os.File

func logrec(step, method, url string, status int, body string) {
	rec := map[string]any{"step": step, "method": method, "url": url,
		"status": status, "body": body}
	data, _ := json.Marshal(rec)
	fmt.Fprintln(logf, string(data))
	if len(body) > 300 {
		body = body[:300]
	}
	fmt.Printf("== %s %s %s -> %d %s\n", step, method, url, status, body)
}

type fingerprint struct {
	name string
	spec utls.ClientHelloID // HelloRandomized etc.
	plainTLS bool
}

func (fp fingerprint) dial() (net.Conn, string, error) {
	conn, err := net.DialTimeout("tcp", "web-api.solarvpn.com:443", 15*time.Second)
	if err != nil {
		return nil, "", err
	}
	var uconn *utls.UConn
	if fp.plainTLS {
		tconn := tls.Client(conn, &tls.Config{ServerName: "web-api.solarvpn.com"})
		if err := tconn.Handshake(); err != nil {
			conn.Close()
			return nil, "", err
		}
		return tconn, tconn.ConnectionState().NegotiatedProtocol, nil
	}
	uconn = utls.UClient(conn, &utls.Config{ServerName: "web-api.solarvpn.com"}, fp.spec)
	if err := uconn.Handshake(); err != nil {
		conn.Close()
		return nil, "", err
	}
	return uconn, uconn.ConnectionState().NegotiatedProtocol, nil
}

// rawGet sends one handcrafted HTTP/1.1 request with okhttp-ish header order.
func rawGet(conn net.Conn, path string, headers [][2]string) (int, string, error) {
	var sb strings.Builder
	sb.WriteString("GET " + path + " HTTP/1.1\r\n")
	sb.WriteString("Host: web-api.solarvpn.com\r\n")
	for _, kv := range headers {
		sb.WriteString(kv[0] + ": " + kv[1] + "\r\n")
	}
	sb.WriteString("Accept: application/json\r\n")
	sb.WriteString("User-Agent: okhttp/4.12.0\r\n")
	sb.WriteString("Connection: Keep-Alive\r\n\r\n")
	if _, err := conn.Write([]byte(sb.String())); err != nil {
		return 0, "", err
	}
	conn.SetReadDeadline(time.Now().Add(25 * time.Second))
	resp, err := http.ReadResponse(bufio.NewReader(conn), &http.Request{Method: "GET"})
	if err != nil {
		return 0, "", err
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 400_000))
	return resp.StatusCode, string(raw), nil
}

func rawDo(conn net.Conn, method, path string, extra [][2]string, body string) (int, string, error) {
	var sb strings.Builder
	sb.WriteString(method + " " + path + " HTTP/1.1\r\n")
	sb.WriteString("Host: web-api.solarvpn.com\r\n")
	if body != "" {
		sb.WriteString("Content-Type: application/json\r\n")
		sb.WriteString(fmt.Sprintf("Content-Length: %d\r\n", len(body)))
	}
	for _, kv := range extra {
		sb.WriteString(kv[0] + ": " + kv[1] + "\r\n")
	}
	sb.WriteString("Accept: application/json\r\n")
	sb.WriteString("User-Agent: okhttp/4.12.0\r\n")
	sb.WriteString("Connection: Keep-Alive\r\n\r\n")
	sb.WriteString(body)
	if _, err := conn.Write([]byte(sb.String())); err != nil {
		return 0, "", err
	}
	conn.SetReadDeadline(time.Now().Add(25 * time.Second))
	resp, err := http.ReadResponse(bufio.NewReader(conn), &http.Request{Method: method})
	if err != nil {
		return 0, "", err
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 400_000))
	return resp.StatusCode, string(raw), nil
}

// h2Client builds an HTTP/2 client that reuses the fingerprinted dial.
func h2Client(fp fingerprint) *http.Client {
	tr := &http2.Transport{
		DialTLS: func(network, addr string, _ *tls.Config) (net.Conn, error) {
			conn, proto, err := fp.dial()
			if err != nil {
				return nil, err
			}
			if proto != "h2" {
				conn.Close()
				return nil, fmt.Errorf("server negotiated %q, not h2", proto)
			}
			return conn, nil
		},
	}
	return &http.Client{Transport: tr, Timeout: 30 * time.Second}
}

func h2Do(client *http.Client, step, method, path string, headers map[string]string,
	body string) (int, string) {
	var reader io.Reader
	if body != "" {
		reader = strings.NewReader(body)
	}
	req, err := http.NewRequest(method, base+path, reader)
	if err != nil {
		logrec(step, method, path, 0, "build error: "+err.Error())
		return 0, ""
	}
	req.Header.Set("User-Agent", "okhttp/4.12.0")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Content-Type", "application/json")
	for key, value := range headers {
		req.Header.Set(key, value)
	}
	resp, err := client.Do(req)
	if err != nil {
		logrec(step, method, path, 0, "transport error: "+err.Error())
		return 0, ""
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 400_000))
	logrec(step, method, path, resp.StatusCode, string(raw))
	return resp.StatusCode, string(raw)
}

func deepFindString(node any, keys ...string) string {
	switch v := node.(type) {
	case map[string]any:
		for _, key := range keys {
			if value, ok := v[key].(string); ok && value != "" {
				return value
			}
		}
		for _, value := range v {
			if found := deepFindString(value, keys...); found != "" {
				return found
			}
		}
	case []any:
		for _, value := range v {
			if found := deepFindString(value, keys...); found != "" {
				return found
			}
		}
	}
	return ""
}

func deepFirstNumber(node any, keys ...string) float64 {
	switch v := node.(type) {
	case map[string]any:
		for _, key := range keys {
			if value, ok := v[key].(float64); ok {
				return value
			}
		}
		for _, value := range v {
			if found := deepFirstNumber(value, keys...); found != 0 {
				return found
			}
		}
	case []any:
		for _, value := range v {
			if found := deepFirstNumber(value, keys...); found != 0 {
				return found
			}
		}
	}
	return 0
}

func main() {
	logPath := flag.String("log", "api-utls.log", "jsonl output")
	flag.Parse()
	var err error
	logf, err = os.Create(*logPath)
	if err != nil {
		panic(err)
	}
	defer logf.Close()

	fingerprints := []fingerprint{
		{name: "android11-okhttp", spec: utls.HelloAndroid_11_OkHttp},
		{name: "randomized", spec: utls.HelloRandomized},
		{name: "go-stdlib", plainTLS: true},
	}

	winner := -1
	for index, fp := range fingerprints {
		conn, proto, err := fp.dial()
		if err != nil {
			logrec("fingerprint/"+fp.name, "GET", "/app/module_version/v1/versions/get-latest",
				0, "dial: "+err.Error())
			continue
		}
		status, body, err := rawGet(conn, "/app/module_version/v1/versions/get-latest", nil)
		conn.Close()
		if err != nil {
			logrec("fingerprint/"+fp.name, "GET", "/app/module_version/v1/versions/get-latest",
				0, "proto="+proto+" err="+err.Error())
			continue
		}
		logrec("fingerprint/"+fp.name+"(proto="+proto+")", "GET",
			"/app/module_version/v1/versions/get-latest", status, body)
		if status != 418 && status != 403 && status != 0 {
			winner = index
			break
		}
	}
	if winner < 0 {
		fmt.Println("no fingerprint passes the front door; stopping")
		return
	}
	fp := fingerprints[winner]
	fmt.Println("using fingerprint:", fp.name)

	// persistent h1 connection (server chose http/1.1) or h2 client
	conn, proto, err := fp.dial()
	if err != nil {
		logrec("flow", "DIAL", base, 0, err.Error())
		return
	}
	useH2 := proto == "h2"
	var client *http.Client
	if useH2 {
		conn.Close()
		client = h2Client(fp)
	}
	call := func(step, method, path string, headers map[string]string, body string) (int, string) {
		if useH2 {
			return h2Do(client, step, method, path, headers, body)
		}
		var pairs [][2]string
		for key, value := range headers {
			pairs = append(pairs, [2]string{key, value})
		}
		status, body, err := rawDo(conn, method, path, pairs, body)
		if err != nil {
			// reconnect once
			conn, _, err = fp.dial()
			if err != nil {
				logrec(step, method, path, 0, "redial: "+err.Error())
				return 0, ""
			}
			status, body, err = rawDo(conn, method, path, pairs, body)
			if err != nil {
				logrec(step, method, path, 0, "retry: "+err.Error())
				return 0, ""
			}
		}
		logrec(step, method, path, status, body)
		return status, body
	}

	// register
	email := fmt.Sprintf("solar.test.%d%d@gmail.com", rand.Intn(1e6), time.Now().Unix()%1e6)
	session := fmt.Sprintf("%08x-%04x-%04x-%04x-%012x",
		rand.Uint32(), rand.Intn(1<<16), rand.Intn(1<<16), rand.Intn(1<<16), rand.Int63n(1<<48))
	status, body := call("register", "POST", "/shared/module_auth/v1/auth/register",
		map[string]string{"sessionId": session},
		fmt.Sprintf(`{"email":%q,"password":"SolarTest2026!","language":"en"}`, email))

	var payload map[string]any
	json.Unmarshal([]byte(body), &payload)
	access := deepFindString(payload, "accessToken", "access_token", "token")
	fmt.Printf("register: status=%d access=%v\n", status, access != "")

	// server list
	status, body = call("servers", "GET", "/app/module_server/v1/servers/get-list",
		map[string]string{"sessionId": session, "Authorization": "Bearer " + access}, "")
	if status != 200 {
		call("servers-noauth", "GET", "/app/module_server/v1/servers/get-list",
			map[string]string{"sessionId": session}, "")
	}
	var servers map[string]any
	json.Unmarshal([]byte(body), &servers)
	serverID := deepFirstNumber(servers, "id", "server_id")
	fmt.Printf("first server id: %v\n", serverID)

	// wg certs
	bodies := []string{
		fmt.Sprintf(`{"server_id":%d,"proto":"wireguard","platform":"android"}`, int64(serverID)),
		fmt.Sprintf(`{"server_id":%d}`, int64(serverID)),
		fmt.Sprintf(`{"server_id":%d,"cybersec":0,"platform":"android","device-info":"android"}`, int64(serverID)),
	}
	for index, body := range bodies {
		status, _ = call(fmt.Sprintf("wgcert-%d", index), "POST",
			"/app/module_server/v1/vpn/request-wg-cert",
			map[string]string{"sessionId": session, "Authorization": "Bearer " + access}, body)
		if status == 200 {
			break
		}
	}
	fmt.Println("done")
}
