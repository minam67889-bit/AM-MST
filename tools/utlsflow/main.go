// Command utlsflow talks to Solar VPN's panel behind Cloudflare's fingerprint
// wall. It tries several TLS ClientHello profiles (the app's own Android/okhttp
// one first), records which pass, then drives the full flow:
// probe -> register -> servers/get-list -> request-wg-cert (body variants).
// Responses go to --log as JSONL: {step, method, url, status, body}.
package main

import (
	"bufio"
	"bytes"
	"compress/gzip"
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
	"golang.org/x/net/http2/hpack"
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
	alpnH2   bool           // same hello as `spec`, but offering ALPN h2 like real okhttp
	framed   bool           // speak h2 with okhttp's frame fingerprint, not net/http's
}

// specWithH2 returns the spec of fp with ALPN swapped to ["h2","http/1.1"].
func (fp fingerprint) specWithH2() (*utls.ClientHelloSpec, error) {
	spec, err := utls.UTLSIdToSpec(fp.spec)
	if err != nil {
		return nil, err
	}
	found := false
	for index, ext := range spec.Extensions {
		if _, isAlpn := ext.(*utls.ALPNExtension); isAlpn {
			spec.Extensions[index] = &utls.ALPNExtension{AlpnProtocols: []string{"h2", "http/1.1"}}
			found = true
		}
	}
	if !found {
		spec.Extensions = append(spec.Extensions,
			&utls.ALPNExtension{AlpnProtocols: []string{"h2", "http/1.1"}})
	}
	return &spec, nil
}

func (fp fingerprint) dial() (net.Conn, string, error) {
	return fp.dialHost("web-api.solarvpn.com")
}

func (fp fingerprint) dialHost(host string) (net.Conn, string, error) {
	conn, err := net.DialTimeout("tcp", host+":443", 15*time.Second)
	if err != nil {
		return nil, "", err
	}
	var uconn *utls.UConn
	if fp.plainTLS {
		tconn := tls.Client(conn, &tls.Config{ServerName: host})
		if err := tconn.Handshake(); err != nil {
			conn.Close()
			return nil, "", err
		}
		return tconn, tconn.ConnectionState().NegotiatedProtocol, nil
	}
	if fp.alpnH2 {
		spec, err := fp.specWithH2()
		if err != nil {
			conn.Close()
			return nil, "", err
		}
		uconn = utls.UClient(conn, &utls.Config{ServerName: host}, utls.HelloCustom)
		if err := uconn.ApplyPreset(spec); err != nil {
			conn.Close()
			return nil, "", err
		}
	} else {
		uconn = utls.UClient(conn, &utls.Config{ServerName: host}, fp.spec)
	}
	if err := uconn.Handshake(); err != nil {
		conn.Close()
		return nil, "", err
	}
	return uconn, uconn.ConnectionState().NegotiatedProtocol, nil
}

// rawGet sends one handcrafted HTTP/1.1 request with okhttp-ish header order.
func rawGet(conn net.Conn, path string, headers [][2]string) (int, string, error) {
	return rawGetHost(conn, "web-api.solarvpn.com", path, headers)
}

func rawGetHost(conn net.Conn, host, path string, headers [][2]string) (int, string, error) {
	var sb strings.Builder
	sb.WriteString("GET " + path + " HTTP/1.1\r\n")
	sb.WriteString("Host: " + host + "\r\n")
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

// rawH2Do reproduces okhttp's HTTP/2 client fingerprint: settings
// 1:65536,2:0,4:6291456,6:262144, connection window update 15663105 and the
// pseudo-header order :method,:authority,:scheme,:path. Used when plain
// net/http h2 fingerprints are still rejected.
func rawH2Do(fp fingerprint, step, method, path string, extra [][2]string, body string) (int, string) {
	conn, proto, err := fp.dial()
	if err != nil {
		logrec(step, method, path, 0, "dial: "+err.Error())
		return 0, ""
	}
	defer conn.Close()
	if proto != "h2" {
		logrec(step, method, path, 0, "framed-h2 needs ALPN h2, got "+proto)
		return 0, ""
	}
	conn.SetDeadline(time.Now().Add(30 * time.Second))
	if _, err := conn.Write([]byte(http2.ClientPreface)); err != nil {
		logrec(step, method, path, 0, "preface: "+err.Error())
		return 0, ""
	}
	framer := http2.NewFramer(conn, conn)
	framer.WriteSettings(
		http2.Setting{ID: http2.SettingHeaderTableSize, Val: 65536},
		http2.Setting{ID: http2.SettingEnablePush, Val: 0},
		http2.Setting{ID: http2.SettingInitialWindowSize, Val: 6291456},
		http2.Setting{ID: http2.SettingMaxHeaderListSize, Val: 262144},
	)
	framer.WriteWindowUpdate(0, 15663105)

	var block bytes.Buffer
	encoder := hpack.NewEncoder(&block)
	// pseudo-header order m,a,s,p (okhttp)
	_ = encoder.WriteField(hpack.HeaderField{Name: ":method", Value: method})
	_ = encoder.WriteField(hpack.HeaderField{Name: ":authority", Value: "web-api.solarvpn.com"})
	_ = encoder.WriteField(hpack.HeaderField{Name: ":scheme", Value: "https"})
	_ = encoder.WriteField(hpack.HeaderField{Name: ":path", Value: path})
	_ = encoder.WriteField(hpack.HeaderField{Name: "content-type", Value: "application/json"})
	for _, kv := range extra {
		_ = encoder.WriteField(hpack.HeaderField{Name: strings.ToLower(kv[0]), Value: kv[1]})
	}
	_ = encoder.WriteField(hpack.HeaderField{Name: "accept", Value: "application/json"})
	_ = encoder.WriteField(hpack.HeaderField{Name: "accept-encoding", Value: "gzip"})
	_ = encoder.WriteField(hpack.HeaderField{Name: "user-agent", Value: "okhttp/4.12.0"})

	endStream := body == ""
	if err := framer.WriteHeaders(http2.HeadersFrameParam{
		StreamID:      1,
		BlockFragment: block.Bytes(),
		EndStream:     endStream,
		EndHeaders:    true,
	}); err != nil {
		logrec(step, method, path, 0, "headers: "+err.Error())
		return 0, ""
	}
	if !endStream {
		framer.WriteData(1, true, []byte(body))
	}

	var payload bytes.Buffer
	var headers bytes.Buffer
	statusCode := 0
	for {
		frame, err := framer.ReadFrame()
		if err != nil {
			logrec(step, method, path, 0, "frames: "+err.Error())
			return 0, ""
		}
		switch typed := frame.(type) {
		case *http2.SettingsFrame:
			if !typed.IsAck() {
				framer.WriteSettingsAck()
			}
		case *http2.HeadersFrame:
			headers.Write(typed.HeaderBlockFragment())
			if typed.StreamEnded() {
				goto done
			}
		case *http2.DataFrame:
			payload.Write(typed.Data())
			if typed.StreamEnded() {
				goto done
			}
		case *http2.GoAwayFrame:
			logrec(step, method, path, 0, fmt.Sprintf("goaway code=%v", typed.ErrCode))
			return 0, ""
		case *http2.RSTStreamFrame:
			logrec(step, method, path, 0, "rst stream")
			return 0, ""
		}
	}
done:
	decoder := hpack.NewDecoder(4096, nil)
	fields, err := decoder.DecodeFull(headers.Bytes())
	if err == nil {
		for _, field := range fields {
			if field.Name == ":status" {
				fmt.Sscanf(field.Value, "%d", &statusCode)
			}
		}
	}
	raw := payload.Bytes()
	if bytes.Contains(raw, []byte{0x1f, 0x8b}) { // gzip magic
		if reader, err := gzip.NewReader(bytes.NewReader(raw)); err == nil {
			if decoded, err := io.ReadAll(io.LimitReader(reader, 400_000)); err == nil {
				raw = decoded
			}
		}
	}
	logrec(step, method, path, statusCode, string(raw))
	return statusCode, string(raw)
}

// probeOnce issues one GET against path with fp's stack (h1 raw or h2).
func probeOnce(fp fingerprint, path string) (int, string, string) {
	conn, proto, err := fp.dial()
	if err != nil {
		return 0, "dial: " + err.Error(), ""
	}
	defer conn.Close()
	if proto == "h2" && fp.framed {
		status, body := rawH2Do(fp, "probe", "GET", path, nil, "")
		return status, body, proto
	}
	if proto == "h2" {
		// one-shot h2 request via a transport pinned to this fingerprint
		client := h2Client(fp)
		resp, err := client.Get(base + path)
		if err != nil {
			return 0, "h2: " + err.Error(), proto
		}
		defer resp.Body.Close()
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 400_000))
		return resp.StatusCode, string(raw), proto
	}
	status, body, err := rawGet(conn, path, nil)
	if err != nil {
		return 0, "h1: " + err.Error(), proto
	}
	return status, body, proto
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

type headerFlags []string

func (h *headerFlags) String() string { return strings.Join(*h, ";") }
func (h *headerFlags) Set(value string) error {
	*h = append(*h, value)
	return nil
}

func main() {
	logPath := flag.String("log", "api-utls.log", "jsonl output")
	probeOnly := flag.Bool("probe-only", false, "single probe then exit")
	var extraHeaders headerFlags
	flag.Var(&extraHeaders, "header", "extra header k=v (repeatable)")
	flag.Parse()
	extra := map[string]string{}
	for _, item := range extraHeaders {
		if key, value, ok := strings.Cut(item, "="); ok {
			extra[key] = value
		}
	}
	var err error
	logf, err = os.Create(*logPath)
	if err != nil {
		panic(err)
	}
	defer logf.Close()

	if *probeOnly {
		fp := fingerprint{name: "okhttp-h2-framed", spec: utls.HelloAndroid_11_OkHttp,
			alpnH2: true, framed: true}
		var pairs [][2]string
		for key, value := range extra {
			pairs = append(pairs, [2]string{key, value})
		}
		conn, proto, err := fp.dial()
		if err != nil {
			fmt.Println("PROBE dial-error", err)
			return
		}
		conn.Close()
		if proto == "h2" {
			status, _ := rawH2Do(fp, "probe-only", "GET",
				"/app/module_version/v1/versions/get-latest", pairs, "")
			fmt.Println("PROBE_STATUS", status)
			return
		}
		conn2, _, err := fp.dial()
		if err != nil {
			fmt.Println("PROBE dial-error", err)
			return
		}
		status, _, err := rawGet(conn2, "/app/module_version/v1/versions/get-latest", pairs)
		conn2.Close()
		if err != nil {
			fmt.Println("PROBE h1-error", err)
			return
		}
		fmt.Println("PROBE_STATUS", status)
		return
	}

	fingerprints := []fingerprint{
		{name: "android11-okhttp", spec: utls.HelloAndroid_11_OkHttp},
		{name: "randomized", spec: utls.HelloRandomized},
		{name: "go-stdlib", plainTLS: true},
	}

	fingerprints = append(fingerprints,
		fingerprint{name: "android11-okhttp+alpn-h2", spec: utls.HelloAndroid_11_OkHttp, alpnH2: true},
		fingerprint{name: "okhttp-h2-framed", spec: utls.HelloAndroid_11_OkHttp, alpnH2: true, framed: true})

	// control: is the marketing website open from this network at all?
	{
		conn, proto, err := fingerprints[0].dialHost("solarvpn.com")
		if err == nil {
			status, body, err := rawGetHost(conn, "solarvpn.com", "/en", nil)
			conn.Close()
			if err == nil {
				logrec("control/website("+proto+")", "GET", "https://solarvpn.com/en",
					status, body)
			} else {
				logrec("control/website("+proto+")", "GET", "https://solarvpn.com/en",
					0, err.Error())
			}
		}
	}

	winner := -1
	for index, fp := range fingerprints {
		status, body, proto := probeOnce(fp, "/app/module_version/v1/versions/get-latest")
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
		for key, value := range extra {
			headers[key] = value
		}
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
