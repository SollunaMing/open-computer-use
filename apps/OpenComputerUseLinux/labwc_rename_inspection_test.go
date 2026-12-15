package main

import (
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"testing"
	"time"

	"github.com/godbus/dbus/v5"
)

func TestObservedRenameMenuReportsOnlyShowingMenuItems(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	app := newFakeApp(t, bus, "Qt")
	const frame = dbus.ObjectPath("/workspace")
	role := slices.Index(atspiRoleNames[:], "menu item")
	if role < 0 {
		t.Fatal("missing menu item role")
	}
	children := []dbus.ObjectPath{"/workspace/rename", "/workspace/properties", "/workspace/hidden", "/workspace/unrelated", "/workspace/button"}
	app.add(t, &fakeNode{path: frame, role: 23, children: children})
	for i, tc := range []struct {
		name  string
		role  uint32
		state [2]uint32
	}{
		{"&Rename…\tF2", uint32(role), states(stateShowing, stateEnabled, stateSensitive)},
		{"File &Properties\tAlt+Return", uint32(role), states(stateShowing)},
		{"Rename", uint32(role), states(stateEnabled, stateSensitive)},
		{"Rename All", uint32(role), states(stateShowing, stateEnabled, stateSensitive)},
		{"Properties", 43, states(stateShowing, stateEnabled, stateSensitive)},
	} {
		app.add(t, &fakeNode{path: children[i], parent: frame, role: tc.role, name: tc.name, states: tc.state})
	}
	window := bus.client(t).node(app.name, frame)
	want := map[string]string{"showing_menu_items": "3", "rename_items": "1", "enabled_rename_items": "1",
		"properties_items": "1", "enabled_properties_items": "0"}
	if got := readRenameMenu(window, os.Getpid(), time.Now().Add(time.Second)); !reflect.DeepEqual(got, want) {
		t.Fatalf("menu hints = %v; want %v", got, want)
	}
	if app.called("Text.GetText") || app.called("Action.DoAction") || app.called("Component.GrabFocus") {
		t.Fatal("menu inspection read field contents or attempted to interact")
	}
}

func TestObservedRenameFieldReportsOnlyExactFocusedFixtureName(t *testing.T) {
	bus := startFakeBus(t, filepath.Join(t.TempDir(), "bus"))
	for _, tc := range []struct {
		name, value, focused, matches string
		role                          uint32
		focus, editable               bool
	}{
		{"exact", renameFixtureSource, "1", "1", 79, true, true},
		{"different", "todo_list_Jan_2", "1", "0", 79, true, true},
		{"not focused", renameFixtureSource, "0", "0", 79, false, true},
		{"not editable", renameFixtureSource, "0", "0", 79, true, false},
		{"non-text role", renameFixtureSource, "0", "0", 43, true, false},
		{"password", renameFixtureSource, "", "", 40, true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			app := newFakeApp(t, bus, "Qt")
			const frame = dbus.ObjectPath("/workspace")
			const field = dbus.ObjectPath("/workspace/entry")
			app.add(t, &fakeNode{path: frame, role: 23, children: []dbus.ObjectPath{field}})
			bits := []int{stateShowing, stateEnabled, stateSensitive}
			if tc.editable {
				bits = append(bits, stateEditable)
			}
			if tc.focus {
				bits = append(bits, stateFocused)
			}
			app.add(t, &fakeNode{path: field, parent: frame, role: tc.role, text: tc.value,
				states: states(bits...), interfaces: []string{"Text"}})
			window := bus.client(t).node(app.name, frame)
			hints := readRenameField(window, os.Getpid(), time.Now().Add(time.Second))
			var expected map[string]string
			if tc.focused != "" {
				flag := func(v bool) string {
					if v {
						return "1"
					}
					return "0"
				}
				text := tc.role == 79
				expected = map[string]string{
					"focused_editable_fields": tc.focused, "source_name_matches": tc.matches,
					"focused_nodes": flag(tc.focus), "focused_text_interfaces": flag(tc.focus),
					"focused_text_roles":     flag(tc.focus && text),
					"focused_editable_roles": flag(tc.focus && tc.editable && text),
					"editable_text_roles":    flag(tc.editable && text),
				}
			}
			if !reflect.DeepEqual(hints, expected) {
				t.Fatalf("hints = %v; want %v", hints, expected)
			}
			if tc.focused != "1" && app.called("Text.GetText") {
				t.Fatal("text was read from an ineligible field")
			}
			if app.called("Component.GrabFocus") || app.called("EditableText.SetTextContents") || app.called("Action.DoAction") {
				t.Fatal("inspection must never mutate the window")
			}
		})
	}
}
