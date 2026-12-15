package main

import (
	"strconv"
	"strings"
	"time"
)

const renameFixtureSource = "todo_list_Jan_1"

func labwcRenameInspectionTool() toolDefinition {
	return toolDefinition{
		Name:        "inspect_rename_field",
		Description: "Check whether the pinned observed window has a focused editable field matching the public rename fixture name. No text or image is returned. Consumes the observation and sends no input.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("Decimal owner PID from the pinned observation."),
			"observation_id": stringProperty("Current observation of the pinned window."),
		}, []string{"app", "observation_id"}),
	}
}

func labwcRenameMenuInspectionTool() toolDefinition {
	tool := labwcRenameInspectionTool()
	tool.Name = "inspect_rename_menu"
	tool.Description = "Count showing menu items and enabled Rename and Properties items in the pinned window. Consumes the observation and sends no input."
	return tool
}

func readRenameMenu(window *accessible, owner int, deadline time.Time) map[string]string {
	items, rename, renameEnabled, properties, propertiesEnabled := 0, 0, 0, 0, 0
	ok := walkObservedAX(window, owner, deadline, 160, 14, func(n *accessible, role string, st stateSet) bool {
		if role != "menu item" || !st.has(stateShowing) {
			return true
		}
		items++
		// Qt may append an accelerator after a tab or leave mnemonic markers.
		name, _, _ := strings.Cut(n.Name(), "\t")
		name = strings.ToLower(strings.TrimSpace(strings.ReplaceAll(name, "&", "")))
		enabled := st.has(stateEnabled) && st.has(stateSensitive)
		switch name {
		case "rename", "rename...", "rename…":
			rename++
			if enabled {
				renameEnabled++
			}
		case "properties", "file properties", "folder properties":
			properties++
			if enabled {
				propertiesEnabled++
			}
		}
		return true
	})
	if !ok {
		return nil
	}
	return map[string]string{
		"showing_menu_items": strconv.Itoa(items),
		"rename_items":       strconv.Itoa(rename), "enabled_rename_items": strconv.Itoa(renameEnabled),
		"properties_items": strconv.Itoa(properties), "enabled_properties_items": strconv.Itoa(propertiesEnabled),
	}
}

func readRenameField(window *accessible, owner int, deadline time.Time) map[string]string {
	focused, matches := 0, 0
	focusedNodes, focusedTextInterfaces, focusedTextRoles, focusedEditableRoles, editableTextRoles := 0, 0, 0, 0, 0
	ok := walkObservedAX(window, owner, deadline, 160, 14, func(n *accessible, role string, st stateSet) bool {
		isFocused := st.has(stateFocused)
		if role == passwordRole {
			return !isFocused
		}
		if isFocused {
			focusedNodes++
			if hasInterface(n.Interfaces(), "Text") {
				focusedTextInterfaces++
			}
		}
		if role == "entry" || role == "text" {
			editable := st.has(stateEditable) && !st.has(stateReadOnly)
			if editable {
				editableTextRoles++
			}
			if isFocused {
				focusedTextRoles++
				if editable {
					focusedEditableRoles++
					if st.has(stateEnabled) && st.has(stateSensitive) {
						focused++
						if n.CharacterCount() == len(renameFixtureSource) && n.Text(0, len(renameFixtureSource)) == renameFixtureSource {
							matches++
						}
					}
				}
			}
		}
		return true
	})
	if !ok {
		return nil
	}
	return map[string]string{
		"focused_nodes": strconv.Itoa(focusedNodes), "focused_text_interfaces": strconv.Itoa(focusedTextInterfaces),
		"focused_text_roles": strconv.Itoa(focusedTextRoles), "focused_editable_roles": strconv.Itoa(focusedEditableRoles),
		"editable_text_roles": strconv.Itoa(editableTextRoles), "focused_editable_fields": strconv.Itoa(focused),
		"source_name_matches": strconv.Itoa(matches),
	}
}
