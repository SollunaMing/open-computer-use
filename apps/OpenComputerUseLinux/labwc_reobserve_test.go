package main

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"
)

func TestLabwcReobserveOnlyAdvertisedInControlledSessions(t *testing.T) {
	s := newService()
	s.run = func(linuxRequest) (*linuxResponse, error) {
		t.Fatal("unexpected capture")
		return nil, nil
	}
	for _, controlled := range []bool{false, true} {
		if controlled {
			s.labwc = &labwcToolSession{}
		}
		data, err := json.Marshal(handleMCPRequest(map[string]any{"id": 1, "method": "tools/list"}, s))
		if err != nil || strings.Contains(string(data), `"name":"reobserve_window"`) != controlled {
			t.Fatalf("incorrect reobserve_window advertisement: %v, %v", controlled, err)
		}
		if !s.callTool("reobserve_window", map[string]any{"app": "Editor", "observation_id": "unknown"}).IsError {
			t.Fatal("accepted an unknown reference")
		}
	}
}

func TestLabwcReobserveBeforeCapture(t *testing.T) {
	window := atspiRef{Dest: ":1.9", Path: "/editor"}
	box := labwcBox{Width: 32, Height: 24}
	previous := labwcToolObservation{window: window, instance: 123, view: 9, content: box}
	if !previous.sameTarget(window, 123, 9, box) {
		t.Fatal("original target refused")
	}
	if previous.sameTarget(atspiRef{Dest: ":1.10", Path: window.Path}, 123, 9, box) ||
		previous.sameTarget(window, 124, 9, box) || previous.sameTarget(window, 123, 10, box) ||
		previous.sameTarget(window, 123, 9, labwcBox{X: 1, Width: 32, Height: 24}) {
		t.Fatal("replacement target accepted before recapture")
	}
	previous.owner, previous.title, previous.activated = 42, "Document", true
	view := labwcView{ID: 9, PID: 42, Title: "Document", Activated: true, Content: box}
	if !previous.matchesView(window, 123, view) {
		t.Fatal("unchanged view refused")
	}
	otherOwner, renamed, inactive := view, view, view
	otherOwner.PID++
	renamed.Title += " 2"
	inactive.Activated = false
	for _, changed := range []labwcView{otherOwner, renamed, inactive} {
		if previous.matchesView(window, 123, changed) {
			t.Fatal("changed owner, title or activation accepted before recapture")
		}
	}
}

func TestLabwcReobserveDecision(t *testing.T) {
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	for _, tc := range []string{"unchanged", "repaint", "title", "view", "window", "timeout", "expired again", "no pixels", "wrong app", "superseded", "uncertain send"} {
		t.Run(tc, func(t *testing.T) {
			s := newService()
			box := labwcBox{Width: 32, Height: 24}
			bounds := labwcContentFrame(box)
			old := &labwcToolObservation{id: "old", window: atspiRef{Dest: ":1.9", Path: "/editor"},
				instance: 45, view: 7, content: box, expires: time.Now().Add(-3 * time.Second)}
			s.labwc = &labwcToolSession{active: old}
			state := &appSnapshot{App: appDescriptor{Name: "Editor", PID: 123}, window: old.window,
				WindowTitle: "Document", WindowBounds: &bounds, ScreenshotPNGBase64: "aW1hZ2U=", observationID: old.id,
				Elements: []elementRecord{{Index: 7}}}
			s.rememberSnapshot("Editor", state)
			app := "Editor"
			if tc == "wrong app" {
				app = "Browser"
			}
			if tc == "superseded" {
				s.labwc.active = &labwcToolObservation{id: "another"}
			}
			reads, inputs := 0, 0
			s.run = func(req linuxRequest) (*linuxResponse, error) {
				if req.Tool != "get_app_state" {
					inputs++
					if req.Tool != "click" || req.observation == nil || req.observation.id != "fresh" || s.labwc.active != nil {
						t.Fatal("input did not consume the replacement observation")
					}
					if tc == "uncertain send" {
						return nil, errors.New("ack lost")
					}
					return &linuxResponse{OK: true}, nil
				}
				reads++
				if req.App != "Editor" || req.reobserve != old || req.labwc != s.labwc || s.labwc.active != nil || req.IncludeAX == nil || *req.IncludeAX {
					t.Fatal("recapture was not pinned to the original window")
				}
				fresh, next := *old, *state
				fresh.id, next.observationID = "fresh", "fresh"
				fresh.expires = time.Now().Add(time.Second)
				s.labwc.active = &fresh
				switch tc {
				case "repaint":
					next.ScreenshotPNGBase64 = "bmV3"
				case "title":
					next.WindowTitle = "New"
				case "view":
					fresh.view++
				case "window":
					next.window.Path = "/replacement"
				case "timeout":
					return nil, errors.New("timeout")
				case "expired again":
					fresh.expires = old.expires
				case "no pixels":
					next.ScreenshotPNGBase64 = ""
				}
				return &linuxResponse{OK: true, Snapshot: &next}, nil
			}
			args := map[string]any{"app": app, "observation_id": "old"}
			result := s.callTool("reobserve_window", args)
			if tc == "wrong app" || tc == "superseded" {
				if !result.IsError || reads != 0 || inputs != 0 {
					t.Fatal("unexpected access")
				}
				return
			}
			if reads != 1 || inputs != 0 || len(result.Content) != 1 || result.Content[0].Type != "text" {
				t.Fatal("expected one read, no input and no image in the response")
			}
			if tc != "unchanged" && tc != "uncertain send" {
				if !result.IsError || s.labwc.active != nil || strings.Contains(result.Content[0].Text, "observation_id=") {
					t.Fatal("unverified capture granted input")
				}
				return
			}
			if result.IsError || !strings.Contains(result.Content[0].Text, "observation_id=fresh") || len(s.currentSnapshot("123").Elements) != 0 {
				t.Fatal("expected fresh observation without stale AX indexes")
			}
			if !s.callTool("reobserve_window", args).IsError || reads != 1 {
				t.Fatal("old ID replayed")
			}
			click := map[string]any{"app": app, "observation_id": "fresh", "x": 5, "y": 7}
			if s.callTool("click", click).IsError != (tc == "uncertain send") || inputs != 1 {
				t.Fatal("unexpected click status")
			}
			if !s.callTool("reobserve_window", map[string]any{"app": app, "observation_id": "fresh"}).IsError || !s.callTool("click", click).IsError || reads != 1 || inputs != 1 {
				t.Fatal("consumed ID allowed another input")
			}
		})
	}
}
