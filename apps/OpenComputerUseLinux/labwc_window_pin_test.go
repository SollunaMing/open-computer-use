package main

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestLabwcPinSnapshotRequiresExplicitViewID(t *testing.T) {
	for _, tc := range []struct {
		view string
		id   uint64
		ok   bool
	}{
		{`{"id":0,"pid":23,"title":"First"}`, 0, true},
		{`{"id":18446744073709551615,"pid":23,"title":"First"}`, ^uint64(0), true},
		{`{"pid":23}`, 0, false},
		{`{"id":null,"pid":23}`, 0, false},
		{`{"id":"0","pid":23}`, 0, false},
		{`{"id":-1,"pid":23}`, 0, false},
		{`{"id":18446744073709551616,"pid":23}`, 0, false},
		{`null`, 0, false},
	} {
		var doc labwcViewsDocument
		err := json.Unmarshal([]byte(`{"views":[`+tc.view+`]}`), &doc)
		if (err == nil) != tc.ok {
			t.Errorf("view %s: unexpected parse result %v", tc.view, err)
		} else if tc.ok && (len(doc.Views) != 1 || doc.Views[0].ID != tc.id || doc.Views[0].PID != 23 || doc.Views[0].Title != "First") {
			t.Errorf("view %s: identity did not survive decoding", tc.view)
		}
	}
}

func TestLabwcPinRejectsBeforePixels(t *testing.T) {
	pin := labwcWindowPin{app: 23, compositor: 42, view: 9}
	if !pin.matches(23, 42, labwcView{PID: 23, ID: 9}) {
		t.Fatal("original window refused")
	}
	for _, tc := range []struct {
		app, compositor, owner int
		id                     uint64
	}{
		{24, 42, 23, 9},  // another app resolved
		{23, 42, 24, 9},  // portal or other owner
		{23, 43, 23, 9},  // another compositor
		{23, 42, 23, 10}, // another document in the same process
	} {
		if pin.matches(tc.app, tc.compositor, labwcView{PID: tc.owner, ID: tc.id}) {
			t.Fatalf("unexpected match: %+v", tc)
		}
	}
}

func TestLabwcPinMCP(t *testing.T) {
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	s := newService()
	args := map[string]any{"app": "23", "compositor_pid": "42", "view_id": "9007199254740993"}
	listed := func() bool {
		data, err := json.Marshal(handleMCPRequest(map[string]any{"id": 1, "method": "tools/list"}, s))
		if err != nil {
			t.Fatal(err)
		}
		return strings.Contains(string(data), `"name":"observe_window"`)
	}
	s.run = func(linuxRequest) (*linuxResponse, error) {
		t.Fatal("invalid pin reached the capture backend")
		return nil, nil
	}
	if listed() || !s.callTool("observe_window", args).IsError {
		t.Fatal("ordinary MCP accepted a pin")
	}
	s.labwc = &labwcToolSession{}
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "1")
	if listed() || !s.callTool("observe_window", args).IsError {
		t.Fatal("implicit read-back was allowed")
	}
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	if !listed() {
		t.Fatal("missing controlled tool")
	}
	for key, value := range args {
		for _, bad := range []any{nil, "", "0", "-1", "01", " 23", "+9", "Editor", 23.0, "18446744073709551616"} {
			if key == "view_id" && bad == "0" {
				continue
			}
			args[key] = bad
			if !s.callTool("observe_window", args).IsError {
				t.Fatalf("accepted invalid %s: %v", key, bad)
			}
		}
		args[key] = value
	}
	args["include_ax"] = true
	if !s.callTool("observe_window", args).IsError {
		t.Fatal("unexpected argument accepted")
	}
	delete(args, "include_ax")
	delete(args, "view_id")
	if !s.callTool("observe_window", args).IsError {
		t.Fatal("missing view ID must not select the first window")
	}
	args["view_id"] = "9007199254740993"
	for _, mismatch := range []bool{false, true} {
		s.run = func(req linuxRequest) (*linuxResponse, error) {
			if req.Tool != "get_app_state" || req.App != "23" || req.labwc != s.labwc || req.pin == nil ||
				*req.pin != (labwcWindowPin{23, 42, 9007199254740993}) || req.IncludeAX == nil || *req.IncludeAX || s.labwc.active != nil {
				t.Fatal("pin, screenshot-only mode or active state lost")
			}
			box := labwcBox{Width: 32, Height: 24}
			bounds := labwcContentFrame(box)
			snap := &appSnapshot{App: appDescriptor{Name: "Editor", PID: 23}, window: atspiRef{Dest: ":1.9", Path: "/document"}, WindowBounds: &bounds,
				ScreenshotPNGBase64: "aW1hZ2U=", observationID: "fresh"}
			s.labwc.active = &labwcToolObservation{id: "fresh", window: snap.window, owner: 23, instance: 42, view: req.pin.view, content: box, expires: time.Now().Add(time.Second)}
			if mismatch {
				s.labwc.active.view++
			}
			return &linuxResponse{OK: true, Snapshot: snap}, nil
		}
		result := s.callTool("observe_window", args)
		if mismatch {
			if !result.IsError || len(result.Content) != 1 || result.Content[0].Type != "text" || s.labwc.active != nil || s.currentSnapshot("23") != nil {
				t.Fatal("mismatched response exposed pixels, credentials or aliases")
			}
		} else if result.IsError || len(result.Content) != 2 || result.Content[1].Type != "image" || s.labwc.active == nil {
			t.Fatal("missing matched image")
		}
	}
}
