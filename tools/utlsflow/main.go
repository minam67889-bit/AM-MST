// Command utlsflow talks to Solar VPN's panel with the TLS fingerprint of the
// real Android app (utls HelloAndroid_11_OkHttp), because Cloudflare answers
// anything else with 403/418.
//
// Flow: probe -> register -> servers/get-list -> request-wg-cert (body variants)
// Every response is appended to --log as JSONL: {step, method, url, status, body}.
package main

import (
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

func clientWithFingerprint() *http.Client {
	dial := func(network, addr string) (net.Conn, error) {
		conn, err := net.DialTimeout(network, addr, 15*time.Second)
		if err != nil {
			return nil, err
		}
		host, _, _ := net.SplitHostPort(addr)
		uconn := utls.UClient(conn, &utls.Config{ServerName: host},
			utls.HelloAndroid_11_OkHttp)
		if err := uconn.Handshake(); err != nil {
			conn.Close()
			return nil, err
		}
		return uconn, nil
	}
	tr := &http2.Transport{
		DialTLS: func(network, addr string, _ *tls.Config) (net.Conn, error) {
			return dial(network, addr)
		},
	}
	return &http.Client{Transport: tr, Timeout: 30 * time.Second}
}

func do(client *http.Client, step, method, path string, headers map[string]string,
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

// deepFindString walks any JSON for the first string under one of the keys.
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

	client := clientWithFingerprint()

	// 1. front door
	status, _ := do(client, "probe", "GET", "/app/module_version/v1/versions/get-latest", nil, "")
	if status == 418 || status == 403 || status == 0 {
		fmt.Println("front door still closed; stopping")
		return
	}

	// 2. register a throwaway account
	email := fmt.Sprintf("solar.test.%d%d@gmail.com", rand.Intn(1e6), time.Now().Unix()%1e6)
	status, body := do(client, "register", "POST", "/shared/module_auth/v1/auth/register",
		nil, fmt.Sprintf(`{"email":%q,"password":"SolarTest2026!","language":"en"}`, email))

	var payload map[string]any
	json.Unmarshal([]byte(body), &payload)
	access := deepFindString(payload, "accessToken", "access_token", "token")
	refresh := deepFindString(payload, "refreshToken", "refresh_token")
	fmt.Printf("register: status=%d access=%v refresh=%v\n", status, access != "", refresh != "")

	headers := map[string]string{"sessionId": fmt.Sprintf("%08x-%04x-%04x-%04x-%012x",
		rand.Uint32(), rand.Intn(1<<16), rand.Intn(1<<16), rand.Intn(1<<16), rand.Int63n(1<<48))}
	if access != "" {
		headers["Authorization"] = "Bearer " + access
	}

	// 3. server list
	status, body = do(client, "servers", "GET", "/app/module_server/v1/servers/get-list", headers, "")
	if status != 200 {
		// maybe it wants POST or no auth
		do(client, "servers-post", "POST", "/app/module_server/v1/servers/get-list", headers, "{}")
	}
	var servers map[string]any
	json.Unmarshal([]byte(body), &servers)
	serverID := deepFirstNumber(servers, "id", "server_id")
	fmt.Printf("first server id: %v\n", serverID)

	// 4. wg certs: try the plausible body shapes
	bodies := []string{
		fmt.Sprintf(`{"server_id":%d,"proto":"wireguard","platform":"android"}`, int64(serverID)),
		fmt.Sprintf(`{"server_id":%d}`, int64(serverID)),
		fmt.Sprintf(`{"server_id":%d,"cybersec":0,"platform":"android","device-info":"android"}`, int64(serverID)),
	}
	for index, body := range bodies {
		status, _ = do(client, fmt.Sprintf("wgcert-%d", index), "POST",
			"/app/module_server/v1/vpn/request-wg-cert", headers, body)
		if status == 200 {
			break
		}
	}
	fmt.Println("done")
}
