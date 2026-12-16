package main

// Offline regressions for observation-bound scrolling in a controlled labwc
// session. The compositor side is a private Unix socket peer; the Wayland
// session and view snapshot are temporary runtime files, so no real desktop,
// board, or remote machine is touched.

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"syscall"
	"testing"
	"time"
)

const (
	scrollTestID  = "public-id"
	scrollTestApp = "123"
)

type scrollFixture struct {
	service    *service
	obs        *labwcToolObservation
	snapshot   *appSnapshot
	conn, peer *net.UnixConn
	runtimeDir string
	box        labwcBox
	token      labwcObservationToken
	view       labwcView
}

func scrollViewsPath(runtimeDir string) string {
	return filepath.Join(runtimeDir, "labwc", fmt.Sprintf("views-%d.json", os.Getpid()))
}

// writeScrollViews publishes the compositor view snapshot readLabwcViews selects
// for this process's own Wayland socket peer.
func writeScrollViews(t *testing.T, runtimeDir string, views []labwcView) {
	t.Helper()
	doc := labwcViewsDocument{Version: 1, PID: os.Getpid(), WaylandDisplay: "wayland-test", Views: views}
	data, err := json.Marshal(doc)
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(runtimeDir, "labwc")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(scrollViewsPath(runtimeDir), data, 0o600); err != nil {
		t.Fatal(err)
	}
}

// scrollTestWayland creates an isolated runtime directory with a listening
// Wayland socket (whose peer PID is this test process), pins the session kind,
// and publishes views as the compositor snapshot.
func scrollTestWayland(t *testing.T, views []labwcView) string {
	t.Helper()
	t.Cleanup(sessionKindForTest("wayland"))
	runtimeDir, err := os.MkdirTemp("", "lsc-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(runtimeDir) })
	listener, err := net.Listen("unix", filepath.Join(runtimeDir, "wayland-test"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { listener.Close() })
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			conn.Close()
		}
	}()
	t.Setenv("XDG_RUNTIME_DIR", runtimeDir)
	t.Setenv("WAYLAND_DISPLAY", "wayland-test")
	t.Setenv("LABWC_COMPUTER_USE_VIEWS_PATH", "")
	writeScrollViews(t, runtimeDir, views)
	return runtimeDir
}

func scrollSocketpair(t *testing.T) (*net.UnixConn, *net.UnixConn) {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	conn, err := openLabwcPrivateChannel(fds[0])
	if err != nil {
		syscall.Close(fds[1])
		t.Fatal(err)
	}
	peer, err := openLabwcPrivateChannel(fds[1])
	if err != nil {
		conn.Close()
		t.Fatal(err)
	}
	t.Cleanup(func() {
		conn.Close()
		peer.Close()
	})
	return conn, peer
}

// newScrollFixture builds one bound window observation with a current
// screenshot snapshot and a private pointer channel.
func newScrollFixture(t *testing.T) *scrollFixture {
	t.Helper()
	box := labwcBox{X: -50, Y: 80, Width: 32, Height: 24}
	view := labwcView{ID: 7, PID: 123, AppID: "editor", Title: "Editor", Type: "xdg_shell",
		Activated: true, Visible: true,
		Frame: labwcBox{X: -52, Y: 50, Width: 36, Height: 60}, Content: box}
	runtimeDir := scrollTestWayland(t, []labwcView{view})
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	conn, peer := scrollSocketpair(t)
	window := atspiRef{Dest: ":1.9", Path: "/editor"}
	token := labwcObservationToken{0xa1, 0xb2, 0xc3, 0xd4, 0xe5, 0xf6, 0x07, 0x18, 0x29, 0x3a, 0x4b, 0x5c, 0x6d, 0x7e, 0x8f, 0x90}
	obs := &labwcToolObservation{id: scrollTestID, token: token, window: window, instance: os.Getpid(),
		view: view.ID, content: box, app: appDescriptor{Name: "Editor", PID: 123}, windowTitle: "Editor",
		owner: 123, title: "Editor", activated: true, expires: time.Now().Add(time.Minute)}
	svc := newService()
	svc.labwc = &labwcToolSession{active: obs, click: conn}
	svc.run = func(linuxRequest) (*linuxResponse, error) {
		t.Fatal("observation-bound scroll must not invoke action read-back")
		return nil, nil
	}
	bounds := labwcContentFrame(box)
	snapshot := &appSnapshot{App: appDescriptor{Name: "Editor", PID: 123}, window: window,
		WindowTitle: "Editor", WindowBounds: &bounds, ScreenshotPNGBase64: "aW1hZ2U=", observationID: obs.id}
	svc.rememberSnapshot(scrollTestApp, snapshot)
	return &scrollFixture{service: svc, obs: obs, snapshot: snapshot, conn: conn, peer: peer,
		runtimeDir: runtimeDir, box: box, token: token, view: view}
}

func scrollActionArgs(f *scrollFixture) map[string]any {
	return map[string]any{"app": scrollTestApp, "observation_id": f.obs.id,
		"x": 5, "y": 7, "direction": "down", "steps": 2}
}

// scrollPeerExchange stands in for the compositor on the private pointer
// channel: it answers the identity handshake, validates the single scroll
// packet, writes the reply (or half-closes to simulate a lost reply), and then
// requires the client to close without sending another packet.
func scrollPeerExchange(t *testing.T, peer *net.UnixConn, helloPID uint32, reply []byte, check func([]byte) error, mismatch bool) <-chan error {
	t.Helper()
	done := make(chan error, 1)
	go func() {
		defer peer.Close()
		if err := peer.SetDeadline(time.Now().Add(connectTimeout)); err != nil {
			done <- err
			return
		}
		var buffer [64]byte
		n, err := peer.Read(buffer[:])
		if err != nil || string(buffer[:n]) != "LBH1" {
			done <- fmt.Errorf("bad hello: %q (%v)", buffer[:n], err)
			return
		}
		var hello [8]byte
		copy(hello[:], "LBH1")
		binary.LittleEndian.PutUint32(hello[4:], helloPID)
		if _, err := peer.Write(hello[:]); err != nil {
			done <- err
			return
		}
		if mismatch {
			if n, err := peer.Read(buffer[:]); n != 0 || !errors.Is(err, io.EOF) {
				done <- fmt.Errorf("input after mismatched hello: %x (%v)", buffer[:n], err)
				return
			}
			done <- nil
			return
		}
		n, err = peer.Read(buffer[:])
		if err != nil || n != 36 {
			done <- fmt.Errorf("bad scroll packet: n=%d (%v)", n, err)
			return
		}
		if check != nil {
			if err := check(buffer[:n]); err != nil {
				done <- err
				return
			}
		}
		if reply != nil {
			if _, err := peer.Write(reply); err != nil {
				done <- err
				return
			}
		} else if err := peer.CloseWrite(); err != nil {
			done <- err
			return
		}
		if n, err := peer.Read(buffer[:]); n != 0 || !errors.Is(err, io.EOF) {
			done <- fmt.Errorf("unexpected retry after input: %x (%v)", buffer[:n], err)
			return
		}
		done <- nil
	}()
	return done
}

func checkScrollPacket(packet []byte, token labwcObservationToken, x, y, axis, signedSteps int) error {
	if len(packet) != 36 || string(packet[:4]) != "LBW1" {
		return fmt.Errorf("bad scroll packet: %x", packet)
	}
	if !bytes.Equal(packet[4:20], token[:]) {
		return fmt.Errorf("scroll packet token = %x, want %x", packet[4:20], token[:])
	}
	for i, want := range [...]int32{int32(x), int32(y), int32(axis), int32(signedSteps)} {
		if got := int32(binary.LittleEndian.Uint32(packet[20+4*i:])); got != want {
			return fmt.Errorf("scroll field %d = %d, want %d", i, got, want)
		}
	}
	return nil
}

func requirePlainRefusal(t *testing.T, result toolCallResult, text string) {
	t.Helper()
	if !result.IsError || len(result.Content) != 1 || result.Content[0].Type != "text" ||
		result.Content[0].Text != text || result.StructuredContent != nil {
		t.Fatalf("refusal = %+v, want plain text %q", result, text)
	}
}

func requireStructuredStale(t *testing.T, result toolCallResult, app, observationID string) {
	t.Helper()
	if !result.IsError || len(result.Content) != 1 || result.Content[0].Type != "text" ||
		result.Content[0].Text != "Observation changed; no input sent." {
		t.Fatalf("not a stale refusal: %+v", result)
	}
	want := map[string]string{"code": "STALE", "delivery": "not_delivered", "tool": "scroll",
		"app": app, "observation_id": observationID}
	if !reflect.DeepEqual(result.StructuredContent, want) {
		t.Fatalf("structured stale = %v, want %v", result.StructuredContent, want)
	}
}

// requireNoChannelInput closes the client side and proves that no byte (not even
// an identity handshake) reached the pointer channel.
func requireNoChannelInput(t *testing.T, conn, peer *net.UnixConn) {
	t.Helper()
	conn.Close()
	var buffer [1]byte
	if n, err := peer.Read(buffer[:]); n != 0 || !errors.Is(err, io.EOF) {
		t.Fatalf("scroll refusal wrote %d bytes to the channel (%v)", n, err)
	}
}

func TestLabwcScrollToolSchema(t *testing.T) {
	tool := labwcScrollTool()
	if tool.Name != "scroll" {
		t.Fatalf("controlled scroll tool name = %q, want scroll", tool.Name)
	}
	if tool.Description == "" || !reflect.DeepEqual(tool.Annotations, defaultAnnotations()) {
		t.Fatal("scroll tool lacks a description or the default annotations")
	}
	schema := tool.InputSchema
	if schema["additionalProperties"] != false {
		t.Fatal("scroll schema must reject additional properties")
	}
	properties, ok := schema["properties"].(map[string]any)
	keys := []string{"app", "observation_id", "x", "y", "direction", "steps"}
	if !ok || len(properties) != len(keys) {
		t.Fatalf("scroll properties = %v, want exactly %v", properties, keys)
	}
	for _, key := range keys {
		if _, present := properties[key]; !present {
			t.Fatalf("scroll schema lacks %q", key)
		}
	}
	required, ok := schema["required"].([]string)
	if !ok || len(required) != len(keys) {
		t.Fatalf("scroll required = %v, want all of %v", schema["required"], keys)
	}
	for _, key := range keys {
		found := false
		for _, value := range required {
			found = found || value == key
		}
		if !found {
			t.Fatalf("scroll required lacks %q: %v", key, required)
		}
	}
	for _, key := range []string{"app", "observation_id"} {
		if properties[key].(map[string]any)["type"] != "string" {
			t.Fatalf("%s is not a string property", key)
		}
	}
	for _, key := range []string{"x", "y", "steps"} {
		if properties[key].(map[string]any)["type"] != "integer" {
			t.Fatalf("%s is not an integer property", key)
		}
	}
	if enum := properties["direction"].(map[string]any)["enum"]; !reflect.DeepEqual(enum, []string{"up", "down", "left", "right"}) {
		t.Fatalf("direction enum = %v", enum)
	}
	steps := properties["steps"].(map[string]any)
	if steps["minimum"] != 1 || steps["maximum"] != 8 {
		t.Fatalf("steps range = %v..%v, want 1..8", steps["minimum"], steps["maximum"])
	}
}

func TestLabwcScrollControlledMCPWiring(t *testing.T) {
	f := newScrollFixture(t)
	listing := handleMCPRequest(map[string]any{"id": 1, "method": "tools/list"}, f.service)
	response, ok := listing["result"].(map[string]any)
	tools, toolsOK := response["tools"].([]toolDefinition)
	if !ok || !toolsOK {
		t.Fatalf("unexpected tools/list response: %#v", listing)
	}
	want := labwcScrollTool()
	scrolls := 0
	for _, tool := range tools {
		if tool.Name != "scroll" {
			continue
		}
		scrolls++
		if tool.Description != want.Description || !reflect.DeepEqual(tool.InputSchema, want.InputSchema) {
			t.Fatalf("controlled scroll definition = %+v, want %+v", tool, want)
		}
	}
	if scrolls != 1 {
		t.Fatalf("controlled tools/list exposed %d scroll definitions, want 1", scrolls)
	}
	// Strict arguments are enforced through the MCP entry point as well.
	invalid := handleMCPRequest(map[string]any{"id": 2, "method": "tools/call", "params": map[string]any{
		"name": "scroll", "arguments": map[string]any{"app": scrollTestApp, "observation_id": scrollTestID,
			"x": 5, "y": 7, "direction": "down", "steps": 2, "pages": 1}}}, f.service)
	invalidResult, ok := invalid["result"].(toolCallResult)
	if !ok || !invalidResult.IsError || invalidResult.StructuredContent != nil {
		t.Fatalf("invalid MCP scroll = %#v", invalid)
	}
	if f.service.labwc.active != f.obs {
		t.Fatal("invalid MCP scroll consumed the observation")
	}
	// A well-formed call routes through the bound handler and reports the
	// structured stale refusal for an unknown observation ID.
	call := handleMCPRequest(map[string]any{"id": 3, "method": "tools/call", "params": map[string]any{
		"name": "scroll", "arguments": map[string]any{"app": scrollTestApp, "observation_id": "other",
			"x": 5, "y": 7, "direction": "down", "steps": 2}}}, f.service)
	callResult, ok := call["result"].(toolCallResult)
	if !ok {
		t.Fatalf("unexpected scroll call response: %#v", call)
	}
	requireStructuredStale(t, callResult, scrollTestApp, "other")
	requireNoChannelInput(t, f.conn, f.peer)
}

func TestLabwcScrollPacketLayout(t *testing.T) {
	token := labwcObservationToken{0x10, 0x21, 0x32, 0x43, 0x54, 0x65, 0x76, 0x87,
		0x98, 0xa9, 0xba, 0xcb, 0xdc, 0xed, 0xfe, 0x0f}
	for _, tc := range []struct {
		direction        string
		steps            int
		axis, signedStep int
	}{
		{"up", 1, 0, -1},
		{"up", 8, 0, -8},
		{"down", 3, 0, 3},
		{"left", 2, 1, -2},
		{"right", 8, 1, 8},
	} {
		axis, signed, ok := labwcScrollVector(tc.direction, tc.steps)
		if !ok || axis != tc.axis || signed != tc.signedStep {
			t.Fatalf("labwcScrollVector(%q, %d) = %d, %d, %v", tc.direction, tc.steps, axis, signed, ok)
		}
		packet := labwcScrollPacket(token, 21, 17, axis, signed)
		if err := checkScrollPacket(packet, token, 21, 17, axis, signed); err != nil {
			t.Fatal(err)
		}
	}
	for _, bad := range []struct {
		direction string
		steps     int
	}{
		{"up", 0}, {"up", 9}, {"UP", 1}, {"diagonal", 1}, {"", 1}, {"up ", 1},
	} {
		if _, _, ok := labwcScrollVector(bad.direction, bad.steps); ok {
			t.Fatalf("accepted invalid scroll vector %q/%d", bad.direction, bad.steps)
		}
	}
}

func TestLabwcScrollSendRejectsInvalidFields(t *testing.T) {
	conn, peer := scrollSocketpair(t)
	token := labwcObservationToken{0x01}
	for _, tc := range []struct {
		name              string
		conn              *net.UnixConn
		token             labwcObservationToken
		x, y, axis, steps int
	}{
		{"nil channel", nil, token, 1, 1, 0, 1},
		{"zero token", conn, labwcObservationToken{}, 1, 1, 0, 1},
		{"negative x", conn, token, -1, 1, 0, 1},
		{"x overflows int32", conn, token, 1 << 31, 1, 0, 1},
		{"negative y", conn, token, 1, -1, 0, 1},
		{"y overflows int32", conn, token, 1, 1 << 31, 0, 1},
		{"unknown axis", conn, token, 1, 1, 2, 1},
		{"zero steps", conn, token, 1, 1, 0, 0},
		{"too many steps", conn, token, 1, 1, 0, 9},
		{"too few steps", conn, token, 1, 1, 0, -9},
	} {
		t.Run(tc.name, func(t *testing.T) {
			err := sendLabwcObservedScroll(tc.conn, 7, tc.token, tc.x, tc.y, tc.axis, tc.steps)
			if err == nil || !reflect.DeepEqual(kindOf(err), map[string]string{"code": codeInvalidArgs, "delivery": deliveryNotDelivered}) {
				t.Fatalf("send error = %v", err)
			}
		})
	}
	requireNoChannelInput(t, conn, peer)
}

func TestLabwcScrollProtocol(t *testing.T) {
	const pid = 482
	token := labwcObservationToken{0x10, 0x21, 0x32, 0x43, 0x54, 0x65, 0x76, 0x87,
		0x98, 0xa9, 0xba, 0xcb, 0xdc, 0xed, 0xfe, 0x0f}
	x, y, axis, steps := 20, 21, 1, -4
	check := func(packet []byte) error { return checkScrollPacket(packet, token, x, y, axis, steps) }
	for _, tc := range []struct {
		name         string
		helloPID     uint32
		reply        []byte
		mismatch     bool
		wantCode     string
		wantDelivery string
	}{
		{"queued", pid, []byte{0}, false, "", ""},
		{"invalid reply", pid, []byte{1}, false, codeInvalidArgs, deliveryNotDelivered},
		{"stale reply", pid, []byte{2}, false, codeStale, deliveryNotDelivered},
		{"seat reply", pid, []byte{3}, false, codeStateUnavailable, deliveryNotDelivered},
		{"no surface reply", pid, []byte{4}, false, codeStateUnavailable, deliveryNotDelivered},
		{"bad status reply", pid, []byte{5}, false, codeActionFailed, deliveryUncertain},
		{"oversized reply", pid, make([]byte, 10), false, codeActionFailed, deliveryUncertain},
		{"lost reply", pid, nil, false, codeActionFailed, deliveryUncertain},
		{"wrong compositor", pid + 1, nil, true, codeStateUnavailable, deliveryNotDelivered},
	} {
		t.Run(tc.name, func(t *testing.T) {
			conn, peer := scrollSocketpair(t)
			done := scrollPeerExchange(t, peer, tc.helloPID, tc.reply, check, tc.mismatch)
			err := sendLabwcObservedScroll(conn, pid, token, x, y, axis, steps)
			conn.Close()
			if fixtureErr := <-done; fixtureErr != nil {
				t.Fatal(fixtureErr)
			}
			if tc.wantCode == "" {
				if err != nil {
					t.Fatal(err)
				}
				return
			}
			if err == nil || !reflect.DeepEqual(kindOf(err), map[string]string{"code": tc.wantCode, "delivery": tc.wantDelivery}) {
				t.Fatalf("scroll error = %v, want code %s delivery %s", err, tc.wantCode, tc.wantDelivery)
			}
			if tc.mismatch && !errors.Is(err, errLabwcObservedClickIdentity) {
				t.Fatalf("wrong compositor error = %v", err)
			}
		})
	}
}

func TestLabwcScrollObservedSuccess(t *testing.T) {
	for _, tc := range []struct {
		name                 string
		x, y, steps          any
		direction            string
		wantX, wantY         int
		wantAxis, wantSigned int
	}{
		{"up min", 0, 0, 1, "up", 0, 0, 0, -1},
		{"down in image", 5, 7, 3, "down", 5, 7, 0, 3},
		{"left max", 31, 23, 8, "left", 31, 23, 1, -8},
		{"right json numbers", json.Number("10"), json.Number("20"), json.Number("8"), "right", 10, 20, 1, 8},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newScrollFixture(t)
			args := map[string]any{"app": scrollTestApp, "observation_id": f.obs.id,
				"x": tc.x, "y": tc.y, "direction": tc.direction, "steps": tc.steps}
			done := scrollPeerExchange(t, f.peer, uint32(f.obs.instance), []byte{0}, func(packet []byte) error {
				return checkScrollPacket(packet, f.token, tc.wantX, tc.wantY, tc.wantAxis, tc.wantSigned)
			}, false)
			result := f.service.scrollObserved(args)
			f.conn.Close()
			if err := <-done; err != nil {
				t.Fatal(err)
			}
			if result.IsError || len(result.Content) != 1 ||
				result.Content[0].Text != "Targeted scroll queued; application effect unverified." ||
				result.StructuredContent != nil {
				t.Fatalf("success result = %+v", result)
			}
			if f.snapshot.ScreenshotPNGBase64 != "" ||
				f.snapshot.ScreenshotUnavailable != "the screen may have changed after the last action; call get_app_state again" {
				t.Fatal("successful scroll did not invalidate the previous screenshot")
			}
			if f.service.labwc.active != nil {
				t.Fatal("successful scroll left the observation reusable")
			}
			// The same observation ID must not authorize a second scroll.
			replay := f.service.scrollObserved(args)
			requireStructuredStale(t, replay, scrollTestApp, f.obs.id)
		})
	}
}

func TestLabwcScrollObservedStaleRefusals(t *testing.T) {
	rewrite := func(t *testing.T, f *scrollFixture, change func(*labwcView)) {
		view := f.view
		change(&view)
		writeScrollViews(t, f.runtimeDir, []labwcView{view})
	}
	for _, tc := range []struct {
		name   string
		adjust func(t *testing.T, f *scrollFixture, args map[string]any)
	}{
		{"unknown id", func(_ *testing.T, _ *scrollFixture, args map[string]any) {
			args["observation_id"] = "other"
		}},
		{"expired", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.obs.expires = time.Now().Add(-time.Second)
		}},
		{"unbound snapshot", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.snapshot.observationID = ""
		}},
		{"other window", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.snapshot.window = atspiRef{Dest: ":1.10", Path: "/other"}
		}},
		{"no screenshot", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.snapshot.ScreenshotPNGBase64 = ""
		}},
		{"omitted screenshot", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.snapshot.ScreenshotOmitted = true
		}},
		{"bounds changed", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			bounds := labwcContentFrame(labwcBox{X: -50, Y: 81, Width: 32, Height: 24})
			f.snapshot.WindowBounds = &bounds
		}},
		{"snapshot app changed", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.snapshot.App.PID = 999
		}},
		{"observation content", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.obs.content.Width++
		}},
		{"popup pending", func(_ *testing.T, f *scrollFixture, _ map[string]any) {
			f.service.labwc.popup = &labwcPopupObservation{id: "popup-id"}
		}},
		{"view content changed", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Content.Width++ })
		}},
		{"view title changed", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Title = "Renamed" })
		}},
		{"view inactive", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Activated = false })
		}},
		{"view hidden", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Visible = false })
		}},
		{"view minimized", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Minimized = true })
		}},
		{"view shaded", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Shaded = true })
		}},
		{"view type changed", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			rewrite(t, f, func(view *labwcView) { view.Type = "xwayland" })
		}},
		{"duplicate view title", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			other := f.view
			other.ID = 8
			other.Content.X++
			writeScrollViews(t, f.runtimeDir, []labwcView{f.view, other})
		}},
		{"empty view list", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			writeScrollViews(t, f.runtimeDir, nil)
		}},
		{"missing views", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			if err := os.Remove(scrollViewsPath(f.runtimeDir)); err != nil {
				t.Fatal(err)
			}
		}},
		{"views override set", func(t *testing.T, f *scrollFixture, _ map[string]any) {
			t.Setenv("LABWC_COMPUTER_USE_VIEWS_PATH", filepath.Join(f.runtimeDir, "override.json"))
		}},
		{"not wayland", func(t *testing.T, _ *scrollFixture, _ map[string]any) {
			t.Cleanup(sessionKindForTest("x11"))
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newScrollFixture(t)
			args := scrollActionArgs(f)
			if tc.adjust != nil {
				tc.adjust(t, f, args)
			}
			result := f.service.scrollObserved(args)
			requireStructuredStale(t, result, scrollTestApp, args["observation_id"].(string))
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}

func TestLabwcScrollObservedCompositorRefusals(t *testing.T) {
	for _, tc := range []struct {
		name           string
		reply          []byte
		helloDelta     int
		mismatch       bool
		wantText       string
		wantStructured bool
		wantClosed     bool
	}{
		{"stale reply", []byte{2}, 0, false, "Observation changed; no input sent.", true, false},
		{"invalid reply", []byte{1}, 0, false, "invalid targeted scroll; no scroll sent", false, false},
		{"seat reply", []byte{3}, 0, false, "seat not available; no scroll sent", false, false},
		{"no hit reply", []byte{4}, 0, false, "point does not hit the target surface; no scroll sent", false, false},
		{"bad status reply", []byte{5}, 0, false, "scroll reply missing or invalid; observe before trying again", false, true},
		{"oversized reply", make([]byte, 10), 0, false, "scroll reply missing or invalid; observe before trying again", false, true},
		{"lost reply", nil, 0, false, "scroll reply missing or invalid; observe before trying again", false, true},
		{"wrong compositor", nil, 1, true, "click channel did not identify the Wayland compositor; no input sent", false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newScrollFixture(t)
			args := scrollActionArgs(f)
			helloPID := uint32(f.obs.instance + tc.helloDelta)
			done := scrollPeerExchange(t, f.peer, helloPID, tc.reply, func(packet []byte) error {
				return checkScrollPacket(packet, f.token, 5, 7, 0, 2)
			}, tc.mismatch)
			result := f.service.scrollObserved(args)
			if tc.wantClosed {
				if _, err := f.conn.Write([]byte{0}); err == nil {
					t.Fatal("uncertain or unverified scroll left the pointer channel open")
				}
			}
			f.conn.Close()
			if err := <-done; err != nil {
				t.Fatal(err)
			}
			if f.service.labwc.active != nil {
				t.Fatal("scroll attempt left the observation reusable")
			}
			if tc.wantStructured {
				requireStructuredStale(t, result, scrollTestApp, f.obs.id)
				return
			}
			requirePlainRefusal(t, result, tc.wantText)
		})
	}
}

func TestLabwcScrollObservedInvalidArgs(t *testing.T) {
	f := newScrollFixture(t)
	base := func() map[string]any {
		return map[string]any{"app": scrollTestApp, "observation_id": scrollTestID,
			"x": 5, "y": 7, "direction": "down", "steps": 2}
	}
	without := func(key string) func() map[string]any {
		return func() map[string]any {
			args := base()
			delete(args, key)
			return args
		}
	}
	with := func(key string, value any) func() map[string]any {
		return func() map[string]any {
			args := base()
			args[key] = value
			return args
		}
	}
	cases := []struct {
		name string
		args func() map[string]any
	}{
		{"nil args", func() map[string]any { return nil }},
		{"empty args", func() map[string]any { return map[string]any{} }},
		{"missing app", without("app")},
		{"missing observation_id", without("observation_id")},
		{"missing x", without("x")},
		{"missing y", without("y")},
		{"missing direction", without("direction")},
		{"missing steps", without("steps")},
		{"extra pages", with("pages", 1)},
		{"extra element_index", with("element_index", "1")},
		{"app not string", with("app", 123)},
		{"app empty", with("app", "")},
		{"app blank", with("app", "  ")},
		{"app null", with("app", nil)},
		{"id not string", with("observation_id", 1)},
		{"id empty", with("observation_id", "")},
		{"id blank", with("observation_id", "  ")},
		{"id null", with("observation_id", nil)},
		{"x fractional", with("x", 5.5)},
		{"x json fractional", with("x", json.Number("5.5"))},
		{"x negative", with("x", -1)},
		{"x bool", with("x", true)},
		{"x string", with("x", "5")},
		{"x null", with("x", nil)},
		{"x overflow", with("x", float64(1<<40))},
		{"x int64 overflow", with("x", int64(1<<40))},
		{"x NaN", with("x", math.NaN())},
		{"x Inf", with("x", math.Inf(1))},
		{"y fractional", with("y", 7.5)},
		{"y negative", with("y", -1)},
		{"direction upper", with("direction", "UP")},
		{"direction trailing space", with("direction", "up ")},
		{"direction unknown", with("direction", "diagonal")},
		{"direction empty", with("direction", "")},
		{"direction not string", with("direction", 1)},
		{"steps zero", with("steps", 0)},
		{"steps nine", with("steps", 9)},
		{"steps negative", with("steps", -1)},
		{"steps fractional", with("steps", 2.5)},
		{"steps string", with("steps", "2")},
		{"steps bool", with("steps", true)},
		{"steps null", with("steps", nil)},
		{"steps json decimal", with("steps", json.Number("2.0"))},
		{"steps overflow", with("steps", json.Number("99999999999999999999"))},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			result := f.service.scrollObserved(tc.args())
			if !result.IsError || len(result.Content) != 1 || result.Content[0].Type != "text" ||
				result.Content[0].Text == "" || result.StructuredContent != nil {
				t.Fatalf("invalid call result = %+v", result)
			}
			if f.service.labwc.active != f.obs {
				t.Fatal("invalid arguments consumed the observation")
			}
		})
	}
	requireNoChannelInput(t, f.conn, f.peer)
}

func TestLabwcScrollObservedOutsideImageConsumesObservation(t *testing.T) {
	for _, tc := range []struct {
		name string
		x, y any
	}{
		{"x at width", 32, 7},
		{"y at height", 5, 24},
		{"both far outside", 500, 700},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newScrollFixture(t)
			args := scrollActionArgs(f)
			args["x"], args["y"] = tc.x, tc.y
			result := f.service.scrollObserved(args)
			if !result.IsError || len(result.Content) != 1 ||
				result.Content[0].Text != "integer pixel coordinates inside the image are required; no input sent" ||
				result.StructuredContent != nil {
				t.Fatalf("outside-image result = %+v", result)
			}
			if f.service.labwc.active != nil {
				t.Fatal("recognized observation was not consumed before coordinate validation")
			}
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}

func TestLabwcScrollObservedModeGates(t *testing.T) {
	validArgs := func() map[string]any {
		return map[string]any{"app": scrollTestApp, "observation_id": scrollTestID,
			"x": 5, "y": 7, "direction": "down", "steps": 2}
	}
	t.Run("unbound session", func(t *testing.T) {
		result := newService().scrollObserved(validArgs())
		requirePlainRefusal(t, result, "scroll requires a controlled labwc session; no scroll sent")
	})
	t.Run("read-back enabled", func(t *testing.T) {
		f := newScrollFixture(t)
		t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "1")
		result := f.service.scrollObserved(validArgs())
		requirePlainRefusal(t, result, "scroll requires controlled labwc with action read-back disabled; no scroll sent")
		if f.service.labwc.active != f.obs {
			t.Fatal("read-back refusal consumed the observation")
		}
		requireNoChannelInput(t, f.conn, f.peer)
	})
	t.Run("no pointer channel", func(t *testing.T) {
		f := newScrollFixture(t)
		f.service.labwc.click = nil
		result := f.service.scrollObserved(validArgs())
		requirePlainRefusal(t, result, "no private labwc scroll channel; no scroll sent")
		if f.service.labwc.active != f.obs {
			t.Fatal("missing channel refusal consumed the observation")
		}
	})
	t.Run("no bound snapshot", func(t *testing.T) {
		f := newScrollFixture(t)
		delete(f.service.snapshots, scrollTestApp)
		result := f.service.scrollObserved(validArgs())
		requirePlainRefusal(t, result, "No bound window observation is available for 123; no scroll sent")
		if f.service.labwc.active != f.obs {
			t.Fatal("missing snapshot refusal consumed the observation")
		}
		requireNoChannelInput(t, f.conn, f.peer)
	})
}
