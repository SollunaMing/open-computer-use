package main

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/godbus/dbus/v5"
)

func roleIndex(t *testing.T, name string) uint32 {
	t.Helper()
	for i, role := range atspiRoleNames {
		if role == name {
			return uint32(i)
		}
	}
	t.Fatalf("missing AT-SPI role %s", name)
	return 0
}

func TestObservedExportDialogReturnsOnlyFixedHints(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	const frame = dbus.ObjectPath("/export")
	paths := []dbus.ObjectPath{"/export/type", "/export/html", "/export/name", "/export/save", "/export/cancel", "/export/hidden", "/export/unrelated"}
	app.add(t, &fakeNode{path: frame, role: roleIndex(t, "dialog"), children: paths})
	app.add(t, &fakeNode{path: paths[0], parent: frame, role: roleIndex(t, "combo box"), name: "File type", states: states(stateShowing, stateEnabled, stateSensitive, stateFocused, stateExpandable, stateExpanded)})
	app.add(t, &fakeNode{path: paths[1], parent: frame, role: roleIndex(t, "list item"), name: "HTML Document (Calc)", states: states(stateShowing, stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: paths[2], parent: frame, role: roleIndex(t, "entry"), name: "File name", states: states(stateShowing, stateEnabled, stateSensitive, stateEditable)})
	app.add(t, &fakeNode{path: paths[3], parent: frame, role: roleIndex(t, "push button"), name: "Export", states: states(stateShowing, stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: paths[4], parent: frame, role: roleIndex(t, "push button"), name: "Cancel", states: states(stateShowing, stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: paths[5], parent: frame, role: roleIndex(t, "list item"), name: "HTML Document (Calc)", states: states(stateEnabled)})
	app.add(t, &fakeNode{path: paths[6], parent: frame, role: roleIndex(t, "push button"), name: "Delete", states: states(stateShowing, stateEnabled, stateSensitive)})
	want := map[string]string{"visible_controls": "6", "combo_boxes": "1", "editable_entries": "1", "html_calc_labels": "1", "export_buttons": "1", "cancel_buttons": "1", "skipped_directory_lists": "0", "verified_layout_links": "0", "skipped_hidden_menu_links": "0", "format_combo_candidates": "1"}
	want["format_combo_focused"], want["format_combo_expandable"], want["format_combo_expanded"] = "1", "1", "1"
	window := bus.client(t).node(app.name, frame)
	if got, reason := readExportDialog(window, os.Getpid(), time.Now().Add(time.Second), nil); reason != "" || !reflect.DeepEqual(got, want) {
		t.Fatalf("export hints = %v (%q); want %v", got, reason, want)
	}
	for _, method := range []string{"Text.GetText", "Action.DoAction", "Component.GrabFocus", "EditableText.SetTextContents"} {
		if app.called(method) {
			t.Fatalf("inspection invoked %s", method)
		}
	}
}

func TestObservedExportDialogIgnoresHiddenDisabledAndUnrelatedControls(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	const frame = dbus.ObjectPath("/export")
	paths := []dbus.ObjectPath{"/export/html", "/export/disabled", "/export/hidden", "/export/name"}
	app.add(t, &fakeNode{path: frame, role: roleIndex(t, "dialog"), children: paths})
	app.add(t, &fakeNode{path: paths[0], parent: frame, role: roleIndex(t, "menu item"), name: "HTML Document (Calc)", states: states(stateShowing, stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: paths[1], parent: frame, role: roleIndex(t, "push button"), name: "Export", states: states(stateShowing)})
	app.add(t, &fakeNode{path: paths[2], parent: frame, role: roleIndex(t, "push button"), name: "Cancel", states: states(stateEnabled, stateSensitive)})
	app.add(t, &fakeNode{path: paths[3], parent: frame, role: roleIndex(t, "entry"), name: "Password", text: "do-not-read", states: states(stateShowing, stateEnabled, stateSensitive, stateEditable)})
	window := bus.client(t).node(app.name, frame)
	want := map[string]string{"visible_controls": "3", "combo_boxes": "0", "editable_entries": "1",
		"html_calc_labels": "1", "export_buttons": "0", "cancel_buttons": "0", "skipped_directory_lists": "0", "verified_layout_links": "0", "skipped_hidden_menu_links": "0", "format_combo_candidates": "0"}
	want["format_combo_focused"], want["format_combo_expandable"], want["format_combo_expanded"] = "0", "0", "0"
	if got, reason := readExportDialog(window, os.Getpid(), time.Now().Add(time.Second), nil); reason != "" || !reflect.DeepEqual(got, want) {
		t.Fatalf("export hints = %v (%q); want %v", got, reason, want)
	}
	if app.called("Text.GetText") || app.called("Action.DoAction") || app.called("EditableText.SetTextContents") {
		t.Fatal("export inspection read field contents or attempted to interact")
	}
}

func TestExportFormatBoundsAreWindowLocal(t *testing.T) {
	dialog := &frame{Width: 782, Height: 515}
	control := &frame{X: 166, Y: 410, Width: 468, Height: 26}
	if got := exportFormatGeometry(dialog, control); got != "166,410,468,26,782,515" {
		t.Fatalf("unexpected bounds %q", got)
	}
	for _, invalid := range []*frame{nil, dialog, {X: -1, Width: 20, Height: 10}, {X: 781, Width: 2, Height: 10}} {
		if got := exportFormatGeometry(dialog, invalid); got != "" {
			t.Fatalf("invalid bounds returned %q", got)
		}
	}
	if got := exportFormatGeometry(&frame{X: 12, Width: 782, Height: 515}, control); got != "" {
		t.Fatalf("refuse a nonlocal dialog origin, got %q", got)
	}
	for _, label := range []string{"File type:", "&File format:", "~Save as type"} {
		if !exportFormatLabel(label) {
			t.Fatalf("expected fixed label %q", label)
		}
	}
	for _, label := range []string{"", "File name", "File type preview", "HTML Document (Calc)"} {
		if exportFormatLabel(label) {
			t.Fatalf("unexpected selector label %q", label)
		}
	}
}

func TestExportNameAnchorRequiresSameImageAndAdjacentEntry(t *testing.T) {
	anchor := parseExportNameAnchor("12,352,67,14,782,515")
	if anchor == nil {
		t.Fatal("valid File name label not accepted")
	}
	dialog := &frame{Width: 782, Height: 515}
	entry := &frame{X: 93, Y: 344, Width: 576, Height: 35}
	if !anchor.matches(dialog, entry) {
		t.Fatal("adjacent field with the exact image dimensions not matched")
	}
	for _, invalid := range []*frame{nil, {X: 93, Y: 392, Width: 576, Height: 35}, {X: 74, Y: 344, Width: 576, Height: 35},
		{X: 300, Y: 344, Width: 300, Height: 35}, {X: 93, Y: 344, Width: 700, Height: 35}} {
		if anchor.matches(dialog, invalid) {
			t.Fatalf("invalid field matched: %v", invalid)
		}
	}
	if anchor.matches(&frame{Width: 781, Height: 515}, entry) ||
		anchor.matches(&frame{X: 1, Width: 782, Height: 515}, entry) {
		t.Fatal("stale dimensions or nonlocal coordinates accepted")
	}
	for _, invalid := range []string{"", "-1,352,67,14,782,515", "740,352,67,14,782,515", "12,352,67,0,782,515"} {
		if parseExportNameAnchor(invalid) != nil {
			t.Fatalf("invalid label anchor accepted: %q", invalid)
		}
	}
}

func TestExportTargetOnlyComparesUniqueFilenameField(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "GTK")
	const frame, entry, other, extension, save = dbus.ObjectPath("/save"), dbus.ObjectPath("/save/name"), dbus.ObjectPath("/save/other"), dbus.ObjectPath("/save/extension"), dbus.ObjectPath("/save/save")
	const target = "/var/tmp/fixture/workspace/orders.html"
	app.add(t, &fakeNode{path: frame, role: roleIndex(t, "dialog"), name: "Save As", children: []dbus.ObjectPath{entry, other, extension, save}})
	app.add(t, &fakeNode{path: entry, parent: frame, role: roleIndex(t, "entry"), name: "~File name:", text: target,
		states: states(stateShowing, stateEnabled, stateSensitive, stateEditable, stateFocused)})
	app.add(t, &fakeNode{path: other, parent: frame, role: roleIndex(t, "entry"), name: "Password", text: "do-not-report",
		states: states(stateShowing, stateEnabled, stateSensitive, stateEditable)})
	app.add(t, &fakeNode{path: extension, parent: frame, role: roleIndex(t, "check box"), name: "Automatic file name extension",
		states: states(stateShowing, stateEnabled, stateSensitive, stateChecked)})
	app.add(t, &fakeNode{path: save, parent: frame, role: roleIndex(t, "push button"), name: "Save",
		states: states(stateShowing, stateEnabled, stateSensitive)})
	window := bus.client(t).node(app.name, frame)
	want := map[string]string{"file_name_candidates": "1", "file_name_focused": "true", "target_input": "absolute_match",
		"auto_extension_candidates": "1", "auto_extension_checked": "1", "save_buttons": "1"}
	got, reason := readExportDialogWithTarget(window, os.Getpid(), time.Now().Add(time.Second), nil, target)
	if reason != "" || !reflect.DeepEqual(got, want) {
		t.Fatalf("save target comparison = %v (%q); want %v", got, reason, want)
	}
	for _, invalid := range []string{"orders.html", "/tmp/../orders.html", "/tmp/orders.xlsx", "/tmp/a\n.html"} {
		if validExportTarget(invalid) {
			t.Fatalf("invalid export target accepted: %q", invalid)
		}
	}
}

func TestObservedExportInspectionRejectsWrongWindowRole(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	frame := dbus.ObjectPath("/window")
	app.add(t, &fakeNode{path: frame, role: roleIndex(t, "frame")})
	window := bus.client(t).node(app.name, frame)
	if hints, reason := readExportDialog(window, os.Getpid(), time.Now().Add(time.Second), nil); hints != nil || reason != "window_role" {
		t.Fatalf("unexpected result from a frame: %v (%q)", hints, reason)
	}
}

func TestObservedExportInspectionAcceptsFileChooserRole(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	frame := dbus.ObjectPath("/chooser")
	app.add(t, &fakeNode{path: frame, role: roleIndex(t, "file chooser"), name: "Export", states: states(stateShowing)})
	window := bus.client(t).node(app.name, frame)
	hints, reason := readExportDialog(window, os.Getpid(), time.Now().Add(time.Second), nil)
	if reason != "" || hints["visible_controls"] != "1" {
		t.Fatalf("file chooser hints = %v (%q)", hints, reason)
	}
}

func TestObservedExportReportsBudgetAndParentRefusalsWithoutHints(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	const budget, parent, child = dbus.ObjectPath("/large"), dbus.ObjectPath("/parent"), dbus.ObjectPath("/child")
	children := make([]dbus.ObjectPath, 160)
	for i := range children {
		children[i] = child
	}
	app.add(t, &fakeNode{path: budget, role: roleIndex(t, "dialog"), states: states(stateShowing), children: children})
	app.add(t, &fakeNode{path: parent, role: roleIndex(t, "dialog"), states: states(stateShowing), children: []dbus.ObjectPath{child}})
	app.add(t, &fakeNode{path: child, parent: budget, role: roleIndex(t, "entry"), states: states(stateShowing)})
	for path, want := range map[dbus.ObjectPath]string{budget: "ax_budget", parent: "ax_parent_missing"} {
		window := bus.client(t).node(app.name, path)
		if hints, reason := readExportDialog(window, os.Getpid(), time.Now().Add(time.Second), nil); hints != nil || reason != want {
			t.Fatalf("expected refusal %q, got %v (%q)", want, hints, reason)
		}
	}
}

func TestObservedExportVerifiesFlattenedLayoutButRefusesUnprovedAncestry(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	for _, tc := range []struct {
		name, role, reason string
		attached, hidden   bool
	}{
		{"layout", "panel", "", true, false},
		{"format_control", "combo box", "", true, false},
		{"menu_in_dialog", "menu", "", true, false},
		{"hidden_menu", "menu", "", true, true},
		{"hidden_layout", "panel", "ax_parent_state", true, true},
		{"popup_menu", "popup menu", "ax_parent_nested_window", true, false},
		{"nested_window", "dialog", "ax_parent_nested_window", true, false},
		{"file_listing", "tree table", "ax_parent_role", true, false},
		{"unrelated_same_process", "panel", "ax_parent_missing", false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			app := newFakeApp(t, bus, "Qt")
			const root, wrapper, child = dbus.ObjectPath("/export"), dbus.ObjectPath("/export/wrapper"), dbus.ObjectPath("/export/format")
			visible := states(stateShowing)
			app.add(t, &fakeNode{path: root, role: roleIndex(t, "dialog"), states: visible, children: []dbus.ObjectPath{child}})
			var wrapperParent dbus.ObjectPath
			if tc.attached {
				wrapperParent = root
			}
			wrapperState := visible
			if tc.hidden {
				wrapperState = states(stateEnabled)
			}
			app.add(t, &fakeNode{path: wrapper, parent: wrapperParent, role: roleIndex(t, tc.role), states: wrapperState, children: []dbus.ObjectPath{child}})
			app.add(t, &fakeNode{path: child, parent: wrapper, role: roleIndex(t, "list item"), name: "HTML Document (Calc)", states: visible})
			view := bus.client(t).node(app.name, root)
			refusedRole := 0
			hints, refusal := readExportDialog(view, os.Getpid(), time.Now().Add(time.Second), &refusedRole)
			if refusal != tc.reason {
				t.Fatalf("want refusal %q, got %q", tc.reason, refusal)
			}
			if tc.reason == "" && !tc.hidden && (hints["verified_layout_links"] != "1" || hints["html_calc_labels"] != "1") {
				t.Fatalf("expected verified format hint, got %v", hints)
			}
			if tc.reason == "" && tc.hidden && (hints["verified_layout_links"] != "0" || hints["html_calc_labels"] != "0" || hints["skipped_hidden_menu_links"] != "1") {
				t.Fatalf("hidden menu descendants must not contribute hints, got %v", hints)
			}
			if tc.reason != "" && hints != nil {
				t.Fatalf("must not return partial hints: %v", hints)
			}
			wantRole := 0
			if tc.reason == "ax_parent_role" || tc.reason == "ax_parent_nested_window" {
				wantRole = int(roleIndex(t, tc.role))
			}
			if refusedRole != wantRole {
				t.Fatalf("refused role = %d; want %d", refusedRole, wantRole)
			}
		})
	}
}

func TestObservedExportSkipsLargeFileListingButKeepsFormatChoices(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	const dialog, tree, formats = dbus.ObjectPath("/export"), dbus.ObjectPath("/export/files"), dbus.ObjectPath("/export/formats")
	const fileName, htmlFormat = dbus.ObjectPath("/export/files/row"), dbus.ObjectPath("/export/formats/html")
	entries := make([]dbus.ObjectPath, 200)
	for i := range entries {
		entries[i] = fileName
	}
	visible := states(stateShowing)
	app.add(t, &fakeNode{path: dialog, role: roleIndex(t, "dialog"), states: visible, children: []dbus.ObjectPath{tree, formats}})
	app.add(t, &fakeNode{path: tree, parent: dialog, role: roleIndex(t, "tree table"), states: visible, children: entries})
	app.add(t, &fakeNode{path: fileName, parent: tree, role: roleIndex(t, "menu item"), name: "HTML Document (Calc)", states: visible})
	app.add(t, &fakeNode{path: formats, parent: dialog, role: roleIndex(t, "list box"), states: visible, children: []dbus.ObjectPath{htmlFormat}})
	app.add(t, &fakeNode{path: htmlFormat, parent: formats, role: roleIndex(t, "list item"), name: "HTML Document (Calc)", states: visible})
	view := bus.client(t).node(app.name, dialog)
	hints, refusal := readExportDialog(view, os.Getpid(), time.Now().Add(time.Second), nil)
	if refusal != "" || hints["visible_controls"] != "4" || hints["skipped_directory_lists"] != "1" || hints["html_calc_labels"] != "1" {
		t.Fatalf("expected only the actual format label, got %v (%q)", hints, refusal)
	}
}
