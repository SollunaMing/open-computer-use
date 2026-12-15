package main

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/godbus/dbus/v5"
)

func TestPinnedWindowIgnoresActiveAccessibilityDialog(t *testing.T) {
	dir, err := os.MkdirTemp("", "ocu-pin-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Remove(dir) })
	bus := startFakeBus(t, filepath.Join(dir, "b"))
	t.Cleanup(func() { _ = os.Remove(filepath.Join(dir, "b")) })
	browser := newFakeApp(t, bus, "Chromium")
	const frame = dbus.ObjectPath("/browser/frame")
	const popup = dbus.ObjectPath("/browser/popup")
	const root = dbus.ObjectPath("/browser")
	const title = "Orders - Chromium"
	browser.add(t, &fakeNode{path: root, children: []dbus.ObjectPath{popup, frame}})
	const showing = 1<<stateShowing | 1<<stateVisible
	browser.add(t, &fakeNode{path: frame, role: 23, name: title, states: [2]uint32{showing}})
	browser.add(t, &fakeNode{path: popup, role: 16, name: "Bookmark added", states: [2]uint32{showing | 1<<stateActive}})
	client := bus.client(t)
	pid := os.Getpid()
	app := appInfo{node: client.node(browser.name, root), pid: pid}
	front, err := chooseWindow(app)
	if err != nil || front.ref() != browser.ref(popup) {
		t.Fatalf("fixture must select the dialog on the generic path: %v", err)
	}
	pin := labwcWindowPin{app: pid, compositor: 24, view: 0}
	view := labwcView{ID: 0, PID: pid, Title: title, Type: "xdg_shell", Visible: true}
	doc := &labwcViewsDocument{PID: 24, Views: []labwcView{view}}
	window := pin.accessibleFrom(app, doc)
	if window == nil || window.ref() != browser.ref(frame) {
		t.Fatal("active accessibility dialog displaced the pinned window")
	}
	// A same-title compositor view is still ambiguous, even if the requested
	// ID is explicitly supplied and the other view is hidden.
	clone := view
	clone.ID, clone.Visible = 1, false
	doc.Views = append(doc.Views, clone)
	if pin.accessibleFrom(app, doc) != nil {
		t.Fatal("duplicate title bypassed the existing ambiguity guard")
	}
	doc.Views = []labwcView{view}
	doc.PID++
	if pin.accessibleFrom(app, doc) != nil {
		t.Fatal("foreign compositor matched the pin")
	}
}
