package main

import (
	"regexp"
	"strconv"
	"strings"
	"time"
)

const bookmarkManagerURL = "chrome://bookmarks/"
const bookmarkFolderName = "Favorites"

var bookmarkFixtureURL = regexp.MustCompile(`^file:///var/tmp/k3-bookmark-diagnostic-[a-zA-Z0-9_]{1,24}/fixture/workspace/page-[123]\.html$`)

func selectedBookmarkBar(n *accessible, role string, st stateSet) bool {
	return role == "tree item" && st.has(stateShowing) && st.has(stateSelected) && n.Name() == "Bookmarks bar"
}

func labwcBookmarkInspectionTool() toolDefinition {
	tool := labwcPinTool()
	tool.Name = "inspect_bookmark_manager"
	tool.Description = "Read bounded evidence for fixed Chromium Bookmark Manager controls in the exact active labwc window. Returns no page contents or input credential."
	return tool
}

func bookmarkControl(role, name string) string {
	name = strings.TrimSuffix(strings.TrimSuffix(strings.ToLower(strings.TrimSpace(name)), "…"), "...")
	switch {
	case role == "push button" && name == "organize":
		return "organize"
	case (role == "menu item" || role == "push button") && name == "add new bookmark":
		return "add_bookmark"
	case (role == "menu item" || role == "push button") && name == "add new folder":
		return "add_folder"
	}
	return ""
}

func readBookmarkControls(window *accessible, owner int, deadline time.Time) map[string]string {
	_, doc, status := findBoundWebDocument(window, owner, bookmarkManagerURL, deadline)
	result := map[string]string{"document_status": status}
	if doc == nil {
		return result
	}
	counts := map[string]int{"organize": 0, "add_bookmark": 0, "add_folder": 0}
	focused := map[string]int{}
	bounds := map[string]string{}
	windowFrame := window.extentsIn(coordTypeWindow)
	barSelected := 0
	reason := walkObservedAXScopedRefusal(doc, owner, deadline, 128, 12,
		func(n *accessible, role string, state stateSet) bool {
			if selectedBookmarkBar(n, role, state) {
				barSelected++
			}
			if (role != "push button" && role != "menu item") || !state.has(stateShowing) ||
				!state.has(stateEnabled) || !state.has(stateSensitive) {
				return true
			}
			if key := bookmarkControl(role, n.Name()); key != "" {
				counts[key]++
				if state.has(stateFocused) {
					focused[key]++
				}
				if counts[key] == 1 {
					bounds[key] = exportFormatGeometry(windowFrame, n.extentsIn(coordTypeWindow))
				}
			}
			return true
		}, func(role string) bool { return role == "document web" }, nil, true)
	result["controls_status"] = reason
	if reason != "" {
		return result
	}
	result["controls_status"] = "checked"
	// Check the document again after visiting controls; discard evidence on a
	// same-window navigation even if Chromium retained the outer window title.
	var attrs map[string]string
	if !time.Now().Before(deadline) || doc.call(atspiPrefix+"Document.GetAttributes").Store(&attrs) != nil ||
		!matchingDocumentURL(attrs, bookmarkManagerURL) || !time.Now().Before(deadline) {
		return map[string]string{"document_status": "document_changed"}
	}
	for key, count := range counts {
		result[key+"_count"] = strconv.Itoa(count)
		result[key+"_focused"] = strconv.Itoa(focused[key])
		if count == 1 && bounds[key] != "" {
			result[key+"_bounds"] = bounds[key]
		}
	}
	result["bookmark_bar_selected"] = strconv.Itoa(barSelected)
	return result
}

func (s *service) inspectBookmarkManager(args map[string]any) toolCallResult {
	return s.inspectPinnedWindow(args, 3, readBookmarkControls)
}

func labwcBookmarkEditorInspectionTool() toolDefinition {
	tool := labwcPinTool()
	tool.Name = "inspect_bookmark_editor"
	tool.Description = "Read fixed field and button counts and focus in the unique Add folder or Add bookmark dialog. No field values or input credential are returned."
	tool.InputSchema["properties"].(map[string]any)["expected_url"] = stringProperty("Optional exact local HTML URL of the isolated public bookmark fixture. Only match flags are returned.")
	return tool
}

func bookmarkEditorKind(name string) string {
	switch strings.ToLower(strings.TrimSpace(name)) {
	case "add folder", "add new folder":
		return "folder"
	case "add bookmark", "add new bookmark":
		return "bookmark"
	default:
		return ""
	}
}

func bookmarkEditorControl(role, name string, st stateSet) string {
	label := strings.TrimSpace(strings.TrimSuffix(strings.ToLower(strings.TrimSpace(name)), ":"))
	switch role {
	case "entry", "text":
		if !st.has(stateEditable) || st.has(stateReadOnly) {
			return ""
		}
		switch label {
		case "name":
			return "name"
		case "url":
			return "url"
		}
	case "push button":
		switch label {
		case "save", "cancel":
			return label
		}
	}
	return ""
}

func readBookmarkEditor(window *accessible, owner int, deadline time.Time) map[string]string {
	return readBookmarkEditorForPage(window, owner, deadline, "")
}

func readBookmarkEditorForPage(window *accessible, owner int, deadline time.Time, expectedURL string) map[string]string {
	_, doc, status := findBoundWebDocument(window, owner, bookmarkManagerURL, deadline)
	result := map[string]string{"document_status": status}
	if doc == nil {
		return result
	}
	var dialogs []*accessible
	barSelected := 0
	if reason := walkObservedAXWithNested(doc, owner, deadline, 128, 12,
		func(n *accessible, role string, st stateSet) bool {
			if selectedBookmarkBar(n, role, st) {
				barSelected++
			}
			return true
		},
		func(role string) bool { return role == "document web" }, nil, true,
		func(n *accessible, _ stateSet) { dialogs = append(dialogs, n) }); reason != "" {
		result["editor_status"] = reason
		return result
	}
	result["visible_dialogs"] = strconv.Itoa(len(dialogs))
	if len(dialogs) != 1 {
		result["editor_status"] = "dialog_not_unique"
		return result
	}
	dialog := dialogs[0]
	kind := bookmarkEditorKind(dialog.Name())
	if kind == "" {
		result["editor_status"] = "unrecognized_dialog"
		return result
	}
	counts := map[string]int{"name": 0, "url": 0, "save": 0, "cancel": 0}
	focused := map[string]int{}
	enabled := map[string]int{}
	var nameField, urlField *accessible
	if reason := walkObservedAXRefusal(dialog, owner, deadline, 48, 8,
		func(n *accessible, role string, st stateSet) bool {
			if !st.has(stateShowing) || (role != "entry" && role != "text" && role != "push button") {
				return true
			}
			if key := bookmarkEditorControl(role, n.Name(), st); key != "" {
				counts[key]++
				if st.has(stateEnabled) && st.has(stateSensitive) {
					enabled[key]++
					if key == "name" {
						nameField = n
					} else if key == "url" {
						urlField = n
					}
					if st.has(stateFocused) {
						focused[key]++
					}
				}
			}
			return true
		}); reason != "" {
		result["editor_status"] = reason
		return result
	}
	matches := func(n *accessible, field, value string) bool {
		return counts[field] == 1 && n != nil && time.Now().Before(deadline) &&
			n.CharacterCount() == len(value) && n.Text(0, len(value)) == value
	}
	folderNameMatches := kind == "folder" && matches(nameField, "name", bookmarkFolderName)
	if expectedURL != "" {
		result["page_name_matches"] = strconv.FormatBool(kind == "bookmark" && matches(nameField, "name", "Orders"))
		result["page_url_matches"] = strconv.FormatBool(kind == "bookmark" && matches(urlField, "url", expectedURL))
	}
	var attrs map[string]string
	if !time.Now().Before(deadline) || doc.call(atspiPrefix+"Document.GetAttributes").Store(&attrs) != nil ||
		!matchingDocumentURL(attrs, bookmarkManagerURL) || !time.Now().Before(deadline) {
		return map[string]string{"document_status": "document_changed"}
	}
	result["editor_status"], result["editor_kind"] = "checked", kind
	result["bookmark_bar_selected"] = strconv.Itoa(barSelected)
	result["folder_name_matches"] = strconv.FormatBool(folderNameMatches)
	for key, count := range counts {
		result[key+"_count"] = strconv.Itoa(count)
		result[key+"_enabled"] = strconv.Itoa(enabled[key])
		result[key+"_focused"] = strconv.Itoa(focused[key])
	}
	return result
}

func (s *service) inspectBookmarkEditor(args map[string]any) toolCallResult {
	value, provided := args["expected_url"]
	if !provided {
		return s.inspectPinnedWindow(args, 3, readBookmarkEditor)
	}
	expected, ok := value.(string)
	if !ok || !bookmarkFixtureURL.MatchString(expected) {
		return textResult("Expected isolated bookmark fixture URL. No input sent.", true)
	}
	return s.inspectPinnedWindow(args, 4, func(w *accessible, owner int, deadline time.Time) map[string]string {
		return readBookmarkEditorForPage(w, owner, deadline, expected)
	})
}
