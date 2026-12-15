package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/godbus/dbus/v5"
)

func TestSheetDialogHintsStayInsideTheObservedSubtree(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "gtk")
	const dialog = dbus.ObjectPath("/dialog")
	const entry = dbus.ObjectPath("/dialog/entry")
	const ok = dbus.ObjectPath("/dialog/ok")
	const cancel = dbus.ObjectPath("/dialog/cancel")
	app.add(t, &fakeNode{path: dialog, role: 16, name: "Name", children: []dbus.ObjectPath{entry, ok, cancel}})
	app.add(t, &fakeNode{path: entry, parent: dialog, role: 79, text: "Sheet2",
		states: states(stateEditable, stateFocused, stateShowing, stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: ok, parent: dialog, role: 43, name: "OK",
		states: states(stateShowing, stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: cancel, parent: dialog, role: 43, name: "Cancel",
		states: states(stateShowing, stateEnabled, stateSensitive)})
	client := bus.client(t)
	window := client.node(app.name, dialog)
	got, complete := readSheetDialog(window, os.Getpid(), time.Now().Add(time.Second))
	want := sheetDialogHints{true, 1, 1, 1, 1}
	if !complete || got != want {
		t.Fatalf("dialog hints = %+v, complete = %v; want %+v", got, complete, want)
	}
	if _, complete := readSheetDialog(window, os.Getpid()+1, time.Now().Add(time.Second)); complete {
		t.Fatal("foreign owner was accepted")
	}
	if app.called("Component.GrabFocus") || app.called("EditableText.SetTextContents") || app.called("Action.DoAction") {
		t.Fatal("read-only inspection attempted a write, activation, or focus change")
	}
}

func TestMatchedExpiredSheetDialogInspectionConsumesObservation(t *testing.T) {
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	t.Setenv("LABWC_COMPUTER_USE_VIEWS_PATH", "")
	t.Setenv("XDG_SESSION_TYPE", "wayland")
	t.Setenv("WAYLAND_DISPLAY", "wayland-test")
	svc := newService()
	svc.labwc = &labwcToolSession{active: &labwcToolObservation{
		id: "dialog-token", owner: 42, activated: true, expires: time.Now().Add(-time.Second),
	}}
	result := svc.callTool("inspect_sheet_dialog", map[string]any{"app": "42", "observation_id": "dialog-token"})
	if !result.IsError || svc.labwc.active != nil || len(result.StructuredContent) != 0 {
		t.Fatal("expired read did not fail closed and consume the matched token")
	}
}
