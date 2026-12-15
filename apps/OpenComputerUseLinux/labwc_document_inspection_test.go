package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/godbus/dbus/v5"
)

func TestLabwcDocumentURLRequiresUnambiguousLocalHTML(t *testing.T) {
	const expected = "file:///var/tmp/preview/orders.html"
	if !validLocalHTMLURL(expected) || !matchingDocumentURL(map[string]string{"DocURL": expected, "URI": expected}, expected) {
		t.Fatal("rejected the exact local HTML URL")
	}
	for _, raw := range []string{"https://example.invalid/orders.html", "file://other/orders.html", "file:///a/../orders.html", "file:///a%00.html", "file:///orders.html#", "file:///orders.html?"} {
		if validLocalHTMLURL(raw) {
			t.Fatalf("accepted invalid local HTML URL %q", raw)
		}
	}
	if matchingDocumentURL(map[string]string{"DocURL": expected, "URI": "file:///other.html"}, expected) || matchingDocumentURL(nil, expected) {
		t.Fatal("accepted missing or conflicting document metadata")
	}
}

func TestBookmarkEditorReturnsOnlyVerifiedFocusCounts(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "GTK")
	root, doc, dialog := dbus.ObjectPath("/w"), dbus.ObjectPath("/w/doc"), dbus.ObjectPath("/w/doc/dialog")
	field, save, decoy := dbus.ObjectPath("/w/doc/dialog/name"), dbus.ObjectPath("/w/doc/dialog/save"), dbus.ObjectPath("/w/doc/other")
	shown := states(stateShowing, stateEnabled, stateSensitive)
	app.add(t, &fakeNode{path: root, role: roleIndex(t, "frame"), children: []dbus.ObjectPath{doc}})
	app.add(t, &fakeNode{path: doc, parent: root, role: roleIndex(t, "document web"), states: shown,
		interfaces: []string{atspiPrefix + "Document"}, children: []dbus.ObjectPath{dialog, decoy}})
	app.add(t, &fakeNode{path: dialog, parent: doc, role: roleIndex(t, "dialog"), states: shown, name: "Add folder", children: []dbus.ObjectPath{field, save}})
	app.add(t, &fakeNode{path: field, parent: dialog, role: roleIndex(t, "entry"), name: "Name:", text: "private",
		states: states(stateShowing, stateEnabled, stateSensitive, stateEditable, stateFocused)})
	app.add(t, &fakeNode{path: save, parent: dialog, role: roleIndex(t, "push button"), name: "Save", states: states(stateShowing)})
	app.add(t, &fakeNode{path: decoy, parent: doc, role: roleIndex(t, "push button"), name: "Save", states: shown})
	if err := app.conn.ExportMethodTable(map[string]any{"GetAttributes": func() (map[string]string, *dbus.Error) {
		return map[string]string{"DocURL": bookmarkManagerURL}, nil
	}}, doc, atspiPrefix+"Document"); err != nil {
		t.Fatal(err)
	}
	hints := readBookmarkEditor(bus.client(t).node(app.name, root), os.Getpid(), time.Now().Add(time.Second))
	if hints["editor_status"] != "checked" || hints["editor_kind"] != "folder" || hints["name_focused"] != "1" ||
		hints["save_count"] != "1" || hints["save_enabled"] != "0" || hints["url_count"] != "0" {
		t.Fatalf("unexpected editor evidence: %v", hints)
	}
	if app.called("Text.GetText") || app.called("Action.DoAction") {
		t.Fatal("editor inspection read field text or sent input")
	}
}

func TestBookmarkEditorMatchesOnlyExactIsolatedPage(t *testing.T) {
	const expected = "file:///var/tmp/k3-bookmark-diagnostic-aB_c1234/fixture/workspace/page-2.html"
	for _, bad := range []string{
		"https://example.invalid/page-2.html",
		strings.Replace(expected, "file:///", "file://remote/", 1),
		strings.Replace(expected, "workspace", "..", 1),
		strings.Replace(expected, "page-2", "page-4", 1),
		expected + "?x=1",
	} {
		if bookmarkFixtureURL.MatchString(bad) {
			t.Fatalf("accepted out-of-scope URL %q", bad)
		}
	}
	if !bookmarkFixtureURL.MatchString(expected) {
		t.Fatal("rejected the isolated fixture URL")
	}
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "GTK")
	root, doc, dialog := dbus.ObjectPath("/w"), dbus.ObjectPath("/w/doc"), dbus.ObjectPath("/w/doc/dialog")
	name, url, save := dbus.ObjectPath("/w/doc/dialog/name"), dbus.ObjectPath("/w/doc/dialog/url"), dbus.ObjectPath("/w/doc/dialog/save")
	shown := states(stateShowing, stateEnabled, stateSensitive)
	editable := states(stateShowing, stateEnabled, stateSensitive, stateEditable)
	app.add(t, &fakeNode{path: root, role: roleIndex(t, "frame"), children: []dbus.ObjectPath{doc}})
	app.add(t, &fakeNode{path: doc, parent: root, role: roleIndex(t, "document web"), states: shown,
		interfaces: []string{atspiPrefix + "Document"}, children: []dbus.ObjectPath{dialog}})
	app.add(t, &fakeNode{path: dialog, parent: doc, role: roleIndex(t, "dialog"), name: "Add bookmark", states: shown,
		children: []dbus.ObjectPath{name, url, save}})
	app.add(t, &fakeNode{path: name, parent: dialog, role: roleIndex(t, "entry"), name: "Name", text: "Orders", states: editable})
	app.add(t, &fakeNode{path: url, parent: dialog, role: roleIndex(t, "entry"), name: "URL", text: expected, states: editable})
	app.add(t, &fakeNode{path: save, parent: dialog, role: roleIndex(t, "push button"), name: "Save",
		states: states(stateShowing, stateEnabled, stateSensitive, stateFocused)})
	if err := app.conn.ExportMethodTable(map[string]any{"GetAttributes": func() (map[string]string, *dbus.Error) {
		return map[string]string{"DocURL": bookmarkManagerURL}, nil
	}}, doc, atspiPrefix+"Document"); err != nil {
		t.Fatal(err)
	}
	window := bus.client(t).node(app.name, root)
	for want, matched := range map[string]string{expected: "true", strings.Replace(expected, "page-2", "page-3", 1): "false"} {
		hints := readBookmarkEditorForPage(window, os.Getpid(), time.Now().Add(time.Second), want)
		if hints["editor_status"] != "checked" || hints["editor_kind"] != "bookmark" || hints["page_name_matches"] != "true" ||
			hints["page_url_matches"] != matched || hints["save_focused"] != "1" {
			t.Fatalf("unexpected editor evidence: %v", hints)
		}
		for _, value := range hints {
			if value == expected || value == "Orders" {
				t.Fatal("editor returned a field value")
			}
		}
	}
	if app.called("Action.DoAction") || app.called("EditableText.SetTextContents") {
		t.Fatal("editor inspection sent input")
	}
}

func TestBookmarkManagerOnlyReportsEnabledFixedControls(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "GTK")
	const window, document, organize, folder, hidden, unrelated = dbus.ObjectPath("/w"), dbus.ObjectPath("/w/doc"), dbus.ObjectPath("/w/doc/organize"), dbus.ObjectPath("/w/doc/folder"), dbus.ObjectPath("/w/doc/hidden"), dbus.ObjectPath("/w/doc/unrelated")
	app.add(t, &fakeNode{path: window, role: roleIndex(t, "frame"), children: []dbus.ObjectPath{document}})
	app.add(t, &fakeNode{path: document, parent: window, role: roleIndex(t, "document web"), states: states(stateShowing),
		interfaces: []string{atspiPrefix + "Document"}, children: []dbus.ObjectPath{organize, folder, hidden, unrelated}})
	shown := states(stateShowing, stateEnabled, stateSensitive)
	app.add(t, &fakeNode{path: organize, parent: document, role: roleIndex(t, "push button"), name: "Organize", states: states(stateShowing, stateEnabled, stateSensitive, stateFocused)})
	app.add(t, &fakeNode{path: folder, parent: document, role: roleIndex(t, "menu item"), name: "Add new folder…", states: shown})
	app.add(t, &fakeNode{path: hidden, parent: document, role: roleIndex(t, "menu item"), name: "Add new bookmark", states: states(stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: unrelated, parent: document, role: roleIndex(t, "link"), name: "Add new folder", states: shown})
	if err := app.conn.ExportMethodTable(map[string]any{"GetAttributes": func() (map[string]string, *dbus.Error) {
		return map[string]string{"DocURL": bookmarkManagerURL}, nil
	}}, document, atspiPrefix+"Document"); err != nil {
		t.Fatal(err)
	}
	hints := readBookmarkControls(bus.client(t).node(app.name, window), os.Getpid(), time.Now().Add(time.Second))
	if hints["document_status"] != "matched" || hints["controls_status"] != "checked" || hints["organize_count"] != "1" ||
		hints["organize_focused"] != "1" || hints["add_folder_count"] != "1" || hints["add_bookmark_count"] != "0" || hints["organize_bounds"] != "" {
		t.Fatalf("unexpected manager evidence: %v", hints)
	}
	if app.called("Action.DoAction") || app.called("Text.GetText") {
		t.Fatal("manager inspection read a field or sent input")
	}
}

func TestLabwcDocumentInspectionDoesNotWalkPageContents(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "GTK")
	const expected = "file:///var/tmp/preview/orders.html"
	const frame, document, ignored = dbus.ObjectPath("/window"), dbus.ObjectPath("/window/doc"), dbus.ObjectPath("/window/doc/ignored")
	app.add(t, &fakeNode{path: frame, role: roleIndex(t, "frame"), children: []dbus.ObjectPath{document}})
	app.add(t, &fakeNode{path: document, parent: frame, role: roleIndex(t, "document web"),
		states: states(stateShowing), interfaces: []string{atspiPrefix + "Document"}, children: []dbus.ObjectPath{ignored}})
	if err := app.conn.ExportMethodTable(map[string]any{"GetAttributes": func() (map[string]string, *dbus.Error) {
		return map[string]string{"DocURL": expected}, nil
	}}, document, atspiPrefix+"Document"); err != nil {
		t.Fatal(err)
	}
	window := bus.client(t).node(app.name, frame)
	if n, ok, status := inspectBoundWebDocument(window, os.Getpid(), expected, time.Now().Add(time.Second)); n != 1 || !ok || status != "matched" {
		t.Fatalf("document check = %d, %v, %s", n, ok, status)
	}
	if n, ok, status := inspectBoundWebDocument(window, os.Getpid(), "file:///other.html", time.Now().Add(time.Second)); n != 1 || ok || status != "document_url_mismatch" {
		t.Fatalf("mismatching document check = %d, %v, %s", n, ok, status)
	}
	if app.called("Text.GetText") || app.called("Action.DoAction") {
		t.Fatal("document inspection read content or sent input")
	}
}

func TestLabwcDocumentInspectionDoesNotDescendIntoNestedWindows(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "GTK")
	const expected = "file:///var/tmp/preview/orders.html"
	const root, nested, hidden = dbus.ObjectPath("/window"), dbus.ObjectPath("/window/dialog"), dbus.ObjectPath("/window/dialog/document")
	app.add(t, &fakeNode{path: root, role: roleIndex(t, "frame"), children: []dbus.ObjectPath{nested}})
	app.add(t, &fakeNode{path: nested, parent: root, role: roleIndex(t, "dialog"),
		states: states(stateShowing), children: []dbus.ObjectPath{hidden}})
	app.add(t, &fakeNode{path: hidden, parent: nested, role: roleIndex(t, "document web"),
		states: states(stateShowing), interfaces: []string{atspiPrefix + "Document"}})
	attributesRead := make(chan struct{}, 1)
	if err := app.conn.ExportMethodTable(map[string]any{"GetAttributes": func() (map[string]string, *dbus.Error) {
		select {
		case attributesRead <- struct{}{}:
		default:
		}
		return map[string]string{"DocURL": expected}, nil
	}}, hidden, atspiPrefix+"Document"); err != nil {
		t.Fatal(err)
	}
	window := bus.client(t).node(app.name, root)
	if n, ok, status := inspectBoundWebDocument(window, os.Getpid(), expected, time.Now().Add(time.Second)); n != 0 || ok || status != "no_document" {
		t.Fatalf("nested document contributed evidence: %d, %v, %s", n, ok, status)
	}
	select {
	case <-attributesRead:
		t.Fatal("queried a document inside a nested window")
	default:
	}
	if reason := walkObservedAXRefusal(window, os.Getpid(), time.Now().Add(time.Second), 16, 4,
		func(*accessible, string, stateSet) bool { return true }); reason != "ax_nested_window" {
		t.Fatalf("strict dialog walk returned %q", reason)
	}
}
