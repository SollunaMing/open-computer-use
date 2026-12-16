package main

// Offline regressions for the controlled commit_text tool.
//
// The tests drive svc.callTool("commit_text", ...) and the MCP tools/list entry
// point, reusing the controlled scroll fixture and socketpair helpers from
// labwc_scroll_test.go. The compositor side is a private keyboard-channel peer;
// no real desktop, board, or remote machine is touched. The red-test contract:
// commit_text(app, observation_id, text) sends one variable-length LBT1 datagram
// (LBT1 + 16-byte token + raw UTF-8 text) on the private keyboard channel,
// consumes the bound observation, and never replays an uncertain delivery.

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"reflect"
	"strings"
	"testing"
	"time"
)

const commitTextSuccess = "Targeted text queued; application effect unverified."

// newCommitTextFixture reuses the controlled scroll fixture and attaches a
// private keyboard-channel pair to the same session.
func newCommitTextFixture(t *testing.T) (*scrollFixture, *net.UnixConn, *net.UnixConn) {
	t.Helper()
	f := newScrollFixture(t)
	keyboard, peer := scrollSocketpair(t)
	f.service.labwc.keyboard = keyboard
	return f, keyboard, peer
}

func commitTextArgs(f *scrollFixture, text any) map[string]any {
	return map[string]any{"app": scrollTestApp, "observation_id": f.obs.id, "text": text}
}

// requireCommitTextRefusal requires an implemented tool refusal. It rejects the
// legacy callTool "unsupportedTool" result so the red tests cannot pass before
// commit_text exists. Any refusal wording is accepted.
func requireCommitTextRefusal(t *testing.T, result toolCallResult) {
	t.Helper()
	if !result.IsError {
		t.Fatalf("expected an error refusal, got %+v", result)
	}
	if len(result.Content) != 1 || result.Content[0].Type != "text" || result.Content[0].Text == "" {
		t.Fatalf("refusal lacks a text message: %+v", result)
	}
	if strings.Contains(result.Content[0].Text, "unsupportedTool") {
		t.Fatalf("commit_text is not implemented: %+v", result)
	}
	if result.Content[0].Text == commitTextSuccess {
		t.Fatalf("refusal reported success: %+v", result)
	}
}

// requireCommitTextStale requires the confirmed, no-delivery STALE refusal that
// lets a caller obtain a new observation without assuming an application effect.
func requireCommitTextStale(t *testing.T, result toolCallResult, app, observationID string) {
	t.Helper()
	if !result.IsError || len(result.Content) != 1 || result.Content[0].Type != "text" ||
		result.Content[0].Text != "Observation changed; no input sent." {
		t.Fatalf("not a stale refusal: %+v", result)
	}
	want := map[string]string{"code": "STALE", "delivery": "not_delivered", "tool": "commit_text",
		"app": app, "observation_id": observationID}
	if !reflect.DeepEqual(result.StructuredContent, want) {
		t.Fatalf("structured stale = %v, want %v", result.StructuredContent, want)
	}
}

// requireCommitTextPlainRefusal requires a refusal that is not a confirmed
// stale non-delivery: it must not carry the structured STALE content that would
// let a caller treat an uncertain or unrelated refusal as safe to decide again.
func requireCommitTextPlainRefusal(t *testing.T, result toolCallResult) {
	t.Helper()
	requireCommitTextRefusal(t, result)
	if result.StructuredContent != nil {
		t.Fatalf("non-stale refusal carried structured content: %+v", result)
	}
}

// checkCommitTextPacket requires the exact variable-length LBT1 request.
func checkCommitTextPacket(packet []byte, token labwcObservationToken, text string) error {
	want := "LBT1" + string(token[:]) + text
	if len(packet) != len(want) {
		return fmt.Errorf("text packet length = %d, want %d (20 + %d text bytes)", len(packet), len(want), len(text))
	}
	if string(packet[:4]) != "LBT1" {
		return fmt.Errorf("text packet tag = %q, want LBT1", packet[:4])
	}
	if !bytes.Equal(packet[4:20], token[:]) {
		return fmt.Errorf("text packet token = %x, want %x", packet[4:20], token[:])
	}
	if got := string(packet[20:]); got != text {
		return fmt.Errorf("text packet payload = %q, want %q", got, text)
	}
	return nil
}

// textPeerExchange plays the compositor on the private keyboard channel: it
// answers the LBH1 identity handshake, validates the single LBT1 datagram,
// writes reply (or half-closes for a lost reply), and then requires the client
// to close without sending a second request. With mismatch set, the hello reply
// names another compositor and no request may arrive.
func textPeerExchange(t *testing.T, peer *net.UnixConn, helloPID uint32, reply []byte, mismatch bool, check func([]byte) error) <-chan error {
	t.Helper()
	done := make(chan error, 1)
	go func() {
		defer peer.Close()
		if err := peer.SetDeadline(time.Now().Add(connectTimeout)); err != nil {
			done <- err
			return
		}
		var hello [64]byte
		n, err := peer.Read(hello[:])
		if err != nil || n != 4 || string(hello[:n]) != "LBH1" {
			done <- fmt.Errorf("bad keyboard hello: %q (%v)", hello[:n], err)
			return
		}
		var helloReply [8]byte
		copy(helloReply[:], "LBH1")
		binary.LittleEndian.PutUint32(helloReply[4:], helloPID)
		if _, err := peer.Write(helloReply[:]); err != nil {
			done <- err
			return
		}
		if mismatch {
			var buffer [64]byte
			if n, err := peer.Read(buffer[:]); n != 0 || !errors.Is(err, io.EOF) {
				done <- fmt.Errorf("input after mismatched keyboard hello: %x (%v)", buffer[:n], err)
				return
			}
			done <- nil
			return
		}
		var packet [2048]byte
		n, err = peer.Read(packet[:])
		if err != nil {
			done <- fmt.Errorf("read text request: %w", err)
			return
		}
		if check != nil {
			if err := check(packet[:n]); err != nil {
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
		for {
			var extra [64]byte
			n, err := peer.Read(extra[:])
			if n > 0 {
				done <- fmt.Errorf("unexpected request after text commit: %x", extra[:n])
				return
			}
			if err == nil {
				continue
			}
			if errors.Is(err, io.EOF) {
				done <- nil
				return
			}
			done <- fmt.Errorf("waiting for client close after text commit: %w", err)
			return
		}
	}()
	return done
}

func TestLabwcCommitTextToolSchema(t *testing.T) {
	f := newScrollFixture(t)
	keyboard, _ := scrollSocketpair(t)
	capture, _ := scrollSocketpair(t)
	f.service.labwc.keyboard = keyboard
	f.service.labwc.capture = capture

	listing := handleMCPRequest(map[string]any{"id": 1, "method": "tools/list"}, f.service)
	response, ok := listing["result"].(map[string]any)
	tools, toolsOK := response["tools"].([]toolDefinition)
	if !ok || !toolsOK {
		t.Fatalf("unexpected tools/list response: %#v", listing)
	}
	matches := 0
	for _, tool := range tools {
		if tool.Name != "commit_text" {
			continue
		}
		matches++
		if tool.Description == "" {
			t.Fatal("commit_text tool lacks a description")
		}
		schema := tool.InputSchema
		properties, ok := schema["properties"].(map[string]any)
		if !ok {
			t.Fatalf("commit_text schema lacks properties: %#v", schema)
		}
		for _, key := range []string{"app", "observation_id", "text"} {
			property, ok := properties[key].(map[string]any)
			if !ok || property["type"] != "string" {
				t.Fatalf("commit_text %q is not a string property: %#v", key, properties[key])
			}
		}
		required, ok := schema["required"].([]string)
		if !ok || len(required) != 3 {
			t.Fatalf("commit_text required = %#v, want app, observation_id and text", schema["required"])
		}
		for _, key := range []string{"app", "observation_id", "text"} {
			found := false
			for _, value := range required {
				found = found || value == key
			}
			if !found {
				t.Fatalf("commit_text required lacks %q: %v", key, required)
			}
		}
	}
	if matches != 1 {
		t.Fatalf("controlled tools/list exposed %d commit_text tools, want 1", matches)
	}
}

func TestLabwcCommitTextSuccess(t *testing.T) {
	for _, tc := range []struct {
		name string
		text string
	}{
		{"ascii", "Hello, K3!"},
		{"chinese", "中文 K3。"},
		{"mixed unicode", "发票金额：¥1,234.50 — 完成 ✅"},
		{"combining mark", "e\u0301"},
		{"single space", " "},
		{"padded spaces", "  leading and trailing  "},
		{"one byte", "a"},
		{"1024 ascii bytes", strings.Repeat("a", 1024)},
		{"1024 emoji bytes", strings.Repeat("😀", 256)},
		{"1023 cjk bytes", strings.Repeat("中", 341)},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, keyboard, peer := newCommitTextFixture(t)
			args := commitTextArgs(f, tc.text)
			done := textPeerExchange(t, peer, uint32(f.obs.instance), []byte{0}, false, func(packet []byte) error {
				return checkCommitTextPacket(packet, f.token, tc.text)
			})
			result := f.service.callTool("commit_text", args)
			keyboard.Close()
			peerErr := <-done
			if result.IsError || len(result.Content) != 1 || result.Content[0].Type != "text" ||
				result.Content[0].Text != commitTextSuccess {
				t.Fatalf("commit_text result = %+v (peer: %v)", result, peerErr)
			}
			if peerErr != nil {
				t.Fatal(peerErr)
			}
			if len(result.StructuredContent) != 0 {
				t.Fatalf("commit_text success carried structured content: %+v", result.StructuredContent)
			}
			// Text must use the keyboard channel, not the pointer channel.
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}

func TestLabwcCommitTextReplayRefused(t *testing.T) {
	f, keyboard, peer := newCommitTextFixture(t)
	firstArgs := commitTextArgs(f, "first text")
	secondArgs := commitTextArgs(f, "second text")
	done := textPeerExchange(t, peer, uint32(f.obs.instance), []byte{0}, false, func(packet []byte) error {
		return checkCommitTextPacket(packet, f.token, "first text")
	})
	first := f.service.callTool("commit_text", firstArgs)
	replay := f.service.callTool("commit_text", secondArgs)
	keyboard.Close()
	peerErr := <-done
	if first.IsError {
		t.Fatalf("first commit_text = %+v (peer: %v)", first, peerErr)
	}
	requireCommitTextStale(t, replay, scrollTestApp, f.obs.id)
	if peerErr != nil {
		t.Fatal(peerErr)
	}
}

func TestLabwcCommitTextStaleObservationRefused(t *testing.T) {
	for _, tc := range []struct {
		name   string
		adjust func(t *testing.T, f *scrollFixture)
		id     string
	}{
		{"expired", func(_ *testing.T, f *scrollFixture) {
			f.obs.expires = time.Now().Add(-time.Second)
		}, scrollTestID},
		{"unknown id", nil, "other-id"},
		{"unbound snapshot", func(_ *testing.T, f *scrollFixture) {
			f.snapshot.observationID = ""
		}, scrollTestID},
		{"no screenshot", func(_ *testing.T, f *scrollFixture) {
			f.snapshot.ScreenshotPNGBase64 = ""
		}, scrollTestID},
		{"other window", func(_ *testing.T, f *scrollFixture) {
			f.snapshot.window = atspiRef{Dest: ":1.10", Path: "/other"}
		}, scrollTestID},
		{"views changed", func(t *testing.T, f *scrollFixture) {
			view := f.view
			view.Content.Width++
			writeScrollViews(t, f.runtimeDir, []labwcView{view})
		}, scrollTestID},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, keyboard, peer := newCommitTextFixture(t)
			if tc.adjust != nil {
				tc.adjust(t, f)
			}
			args := commitTextArgs(f, "stale text")
			args["observation_id"] = tc.id
			result := f.service.callTool("commit_text", args)
			requireCommitTextStale(t, result, scrollTestApp, tc.id)
			requireNoChannelInput(t, keyboard, peer)
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}

func TestLabwcCommitTextUnknownDelivery(t *testing.T) {
	for _, tc := range []struct {
		name  string
		reply []byte
	}{
		{"lost reply", nil},
		{"two byte reply", []byte{0, 0}},
		{"oversized reply", make([]byte, 10)},
		{"unrecognised status", []byte{5}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, keyboard, peer := newCommitTextFixture(t)
			args := commitTextArgs(f, "unknown delivery")
			done := textPeerExchange(t, peer, uint32(f.obs.instance), tc.reply, false, func(packet []byte) error {
				return checkCommitTextPacket(packet, f.token, "unknown delivery")
			})
			first := f.service.callTool("commit_text", args)
			requireCommitTextPlainRefusal(t, first)
			// The consumed observation must not authorize a retry.
			replay := f.service.callTool("commit_text", args)
			requireCommitTextRefusal(t, replay)
			keyboard.Close()
			if err := <-done; err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestLabwcCommitTextCompositorRefusals(t *testing.T) {
	for _, status := range []byte{1, 2, 3, 4} {
		t.Run(fmt.Sprintf("status %d", status), func(t *testing.T) {
			f, keyboard, peer := newCommitTextFixture(t)
			args := commitTextArgs(f, "refused text")
			done := textPeerExchange(t, peer, uint32(f.obs.instance), []byte{status}, false, func(packet []byte) error {
				return checkCommitTextPacket(packet, f.token, "refused text")
			})
			result := f.service.callTool("commit_text", args)
			if status == 2 {
				requireCommitTextStale(t, result, scrollTestApp, f.obs.id)
			} else {
				requireCommitTextPlainRefusal(t, result)
			}
			keyboard.Close()
			if err := <-done; err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestLabwcCommitTextWrongCompositor(t *testing.T) {
	f, keyboard, peer := newCommitTextFixture(t)
	args := commitTextArgs(f, "wrong compositor")
	done := textPeerExchange(t, peer, uint32(f.obs.instance+1), nil, true, nil)
	result := f.service.callTool("commit_text", args)
	requireCommitTextPlainRefusal(t, result)
	keyboard.Close()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

func TestLabwcCommitTextInvalidText(t *testing.T) {
	for _, tc := range []struct {
		name string
		text string
	}{
		{"empty", ""},
		{"newline", "line\nbreak"},
		{"only newline", "\n"},
		{"carriage return", "line\rbreak"},
		{"tab", "tab\there"},
		{"nul", "nul\x00byte"},
		{"control embedded", "ok\x00ok"},
		{"bell", "bell\x07"},
		{"vertical tab", "vt\x0b"},
		{"form feed", "ff\x0c"},
		{"escape", "esc\x1b"},
		{"delete", "del\x7f"},
		{"c1 control", "c1\u0085"},
		{"line separator", "line\u2028sep"},
		{"paragraph separator", "para\u2029sep"},
		{"bidi override", "\u202e"},
		{"bom", "\ufefftext"},
		{"zero width space", "zero\u200bwidth"},
		{"non-breaking space", "nbsp\u00a0here"},
		{"invalid utf8 byte", "bad\xff"},
		{"truncated utf8", "bad\xe4\xb8"},
		{"surrogate utf8", "bad\xed\xa0\x80"},
		{"1025 ascii bytes", strings.Repeat("a", 1025)},
		{"1026 cjk bytes", strings.Repeat("中", 342)},
		{"1025 emoji bytes", strings.Repeat("😀", 256) + "a"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, keyboard, peer := newCommitTextFixture(t)
			result := f.service.callTool("commit_text", commitTextArgs(f, tc.text))
			requireCommitTextPlainRefusal(t, result)
			requireNoChannelInput(t, keyboard, peer)
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}

func TestLabwcCommitTextArgumentValidation(t *testing.T) {
	base := func() map[string]any {
		return map[string]any{"app": scrollTestApp, "observation_id": scrollTestID, "text": "valid text"}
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
	for _, tc := range []struct {
		name string
		args func() map[string]any
	}{
		{"nil args", func() map[string]any { return nil }},
		{"empty args", func() map[string]any { return map[string]any{} }},
		{"missing app", without("app")},
		{"missing observation_id", without("observation_id")},
		{"missing text", without("text")},
		{"extra field", with("pages", 1)},
		{"app not string", with("app", 123)},
		{"app empty", with("app", "")},
		{"app blank", with("app", "  ")},
		{"app null", with("app", nil)},
		{"observation_id not string", with("observation_id", 1)},
		{"observation_id empty", with("observation_id", "")},
		{"observation_id null", with("observation_id", nil)},
		{"text not string number", with("text", 123)},
		{"text not string bool", with("text", true)},
		{"text not string null", with("text", nil)},
		{"text not string list", with("text", []any{"a"})},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, keyboard, peer := newCommitTextFixture(t)
			result := f.service.callTool("commit_text", tc.args())
			requireCommitTextRefusal(t, result)
			requireNoChannelInput(t, keyboard, peer)
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}

func TestLabwcCommitTextNoChannel(t *testing.T) {
	t.Run("controlled session without keyboard channel", func(t *testing.T) {
		f := newScrollFixture(t) // The private keyboard channel is absent.
		result := f.service.callTool("commit_text", commitTextArgs(f, "no keyboard channel"))
		requireCommitTextPlainRefusal(t, result)
		// No fallback to the pointer channel or any global input path.
		requireNoChannelInput(t, f.conn, f.peer)
	})
	t.Run("unbound session", func(t *testing.T) {
		svc := newService()
		svc.run = func(linuxRequest) (*linuxResponse, error) {
			t.Fatal("unbound commit_text must not invoke the runtime")
			return nil, nil
		}
		result := svc.callTool("commit_text", map[string]any{
			"app": scrollTestApp, "observation_id": scrollTestID, "text": "unbound text"})
		requireCommitTextPlainRefusal(t, result)
	})
}
