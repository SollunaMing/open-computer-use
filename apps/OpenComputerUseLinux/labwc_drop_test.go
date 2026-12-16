package main

// Offline regressions for controlled two-window drop: prepare_drop consumes a
// non-activated target; drag_between sends LBX1 from the active source to it.

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"os"
	"testing"
	"time"
)

const (
	dropTargetApp  = "456"
	dropTargetID   = "target-id"
	dropTargetView = 9
)

// dropTarget adds a second window with a different PID and view from the
// fixture's source and remembers its bound snapshot.
func dropTarget(t *testing.T, f *scrollFixture, activated bool) *labwcToolObservation {
	t.Helper()
	view := labwcView{ID: dropTargetView, PID: 456, AppID: "target-app", Title: "Target", Type: "xdg_shell",
		Activated: activated, Visible: true, Frame: labwcBox{X: 298, Y: 170, Width: 44, Height: 66},
		Content: labwcBox{X: 300, Y: 200, Width: 40, Height: 30}}
	writeScrollViews(t, f.runtimeDir, []labwcView{f.view, view})
	obs := &labwcToolObservation{id: dropTargetID, token: labwcObservationToken{1},
		window: atspiRef{Dest: ":1.10", Path: "/target"}, instance: os.Getpid(),
		view: view.ID, content: view.Content, app: appDescriptor{Name: "Target", PID: 456}, windowTitle: "Target",
		owner: 456, title: "Target", activated: activated, expires: time.Now().Add(time.Minute)}
	bounds := labwcContentFrame(view.Content)
	f.service.rememberSnapshot(dropTargetApp, &appSnapshot{App: obs.app, window: obs.window, WindowTitle: "Target",
		WindowBounds: &bounds, ScreenshotPNGBase64: "aW1hZ2U=", observationID: obs.id})
	return obs
}

func dropArgs(f *scrollFixture, target *labwcToolObservation) map[string]any {
	return map[string]any{"app": scrollTestApp, "observation_id": f.obs.id,
		"target_app": dropTargetApp, "target_observation_id": target.id,
		"from_x": 5, "from_y": 7, "to_x": 9, "to_y": 11}
}
func checkDragBetweenPacket(packet []byte, source, target labwcObservationToken, fromX, fromY, toX, toY int) error {
	if len(packet) != 52 || string(packet[:4]) != "LBX1" || !bytes.Equal(packet[4:20], source[:]) ||
		!bytes.Equal(packet[20:36], target[:]) {
		return fmt.Errorf("bad drag_between packet: %x", packet)
	}
	for i, want := range []int32{int32(fromX), int32(fromY), int32(toX), int32(toY)} {
		if got := int32(binary.LittleEndian.Uint32(packet[36+4*i:])); got != want {
			return fmt.Errorf("drag_between field %d = %d, want %d", i, got, want)
		}
	}
	return nil
}

func TestPrepareDrop(t *testing.T) {
	f := newScrollFixture(t)
	target := dropTarget(t, f, false)
	f.service.labwc.active = target
	done := textPeerExchange(t, f.peer, uint32(f.obs.instance), []byte{0}, false, func(p []byte) error {
		if len(p) != 20 || string(p[:4]) != "LBZ1" || !bytes.Equal(p[4:], target.token[:]) {
			return fmt.Errorf("bad prepare_drop packet: %x", p)
		}
		return nil
	})
	args := map[string]any{"app": dropTargetApp, "observation_id": target.id}
	if result := f.service.callTool("prepare_drop", args); result.IsError {
		t.Fatalf("prepare_drop: %+v", result)
	}
	drop := f.service.labwc.drop
	if drop == nil || drop.id != target.id || drop.token != target.token || drop.owner != target.owner ||
		drop.view != target.view || !drop.expires.Equal(target.expires) {
		t.Fatalf("s.labwc.drop = %#v, want consumed target %#v", drop, target)
	}
	if f.service.labwc.active != nil {
		t.Fatal("prepare_drop did not consume the target observation")
	}
	_ = f.conn.Close()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if !f.service.callTool("prepare_drop", args).IsError {
		t.Fatal("replayed prepare_drop")
	}

	// An activated target is refused without touching the pointer channel.
	f = newScrollFixture(t)
	target = dropTarget(t, f, true)
	f.service.labwc.active = target
	if result := f.service.callTool("prepare_drop", map[string]any{"app": dropTargetApp, "observation_id": target.id}); !result.IsError || f.service.labwc.drop != nil {
		t.Fatalf("activated target was prepared: %+v (drop %#v)", result, f.service.labwc.drop)
	}
	requireNoChannelInput(t, f.conn, f.peer)
}

func TestDragBetweenProtocol(t *testing.T) {
	for _, status := range []byte{0, 1, 2, 3, 4, 5} {
		t.Run(fmt.Sprintf("status %d", status), func(t *testing.T) {
			f := newScrollFixture(t)
			target := dropTarget(t, f, false)
			f.service.labwc.active, f.service.labwc.drop = f.obs, target
			args := dropArgs(f, target)
			done := textPeerExchange(t, f.peer, uint32(f.obs.instance), []byte{status}, false, func(p []byte) error {
				return checkDragBetweenPacket(p, f.token, target.token, 5, 7, 9, 11)
			})
			result := f.service.callTool("drag_between", args)
			if result.IsError != (status != 0) || (result.StructuredContent != nil) != (status == 2) {
				t.Fatalf("status %d: %+v", status, result)
			}
			if !f.service.callTool("drag_between", args).IsError {
				t.Fatal("replayed drag_between")
			}
			_ = f.conn.Close()
			if err := <-done; err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestDragBetweenFocusOptIn(t *testing.T) {
	for _, value := range []any{true, false, "true", 1, nil} {
		f := newScrollFixture(t)
		dst := dropTarget(t, f, false)
		f.service.labwc.active, f.service.labwc.drop = f.obs, dst
		args := dropArgs(f, dst)
		args["focus_destination"] = value
		focus, ok := value.(bool)
		if !ok {
			if !f.service.callTool("drag_between", args).IsError {
				t.Fatal("invalid opt-in accepted")
			}
			requireNoChannelInput(t, f.conn, f.peer)
			continue
		}
		done := textPeerExchange(t, f.peer, uint32(f.obs.instance), []byte{0}, false, func(p []byte) error {
			if len(p) != 52 || string(p[:4]) != map[bool]string{true: "LBX2", false: "LBX1"}[focus] {
				return fmt.Errorf("wrong focus mode")
			}
			return nil
		})
		result := f.service.callTool("drag_between", args)
		_ = f.conn.Close()
		if err := <-done; err != nil || result.IsError {
			t.Fatalf("%v: %+v", err, result)
		}
	}
}

func TestDragBetweenRejectsUnboundOrDuplicateTarget(t *testing.T) {
	for name, prepare := range map[string]func(*scrollFixture, *labwcToolObservation) map[string]any{
		"missing target": func(f *scrollFixture, target *labwcToolObservation) map[string]any {
			f.service.labwc.drop = nil
			return dropArgs(f, target)
		},
		"same window": func(f *scrollFixture, _ *labwcToolObservation) map[string]any {
			same := *f.obs
			same.id = "same-id"
			f.service.labwc.drop = &same
			args := dropArgs(f, &same)
			args["target_app"] = scrollTestApp
			return args
		},
		"same pid": func(f *scrollFixture, target *labwcToolObservation) map[string]any {
			same := *target
			same.id, same.owner = "same-pid-id", f.obs.owner
			f.service.labwc.drop = &same
			return dropArgs(f, &same)
		},
		"same view": func(f *scrollFixture, target *labwcToolObservation) map[string]any {
			same := *target
			same.id, same.view = "same-view-id", f.obs.view
			f.service.labwc.drop = &same
			return dropArgs(f, &same)
		},
	} {
		t.Run(name, func(t *testing.T) {
			f := newScrollFixture(t)
			target := dropTarget(t, f, false)
			f.service.labwc.active = f.obs
			args := prepare(f, target)
			if !f.service.callTool("drag_between", args).IsError {
				t.Fatal("accepted an unbound or duplicate target window")
			}
			requireNoChannelInput(t, f.conn, f.peer)
		})
	}
}
