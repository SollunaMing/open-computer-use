package main

import (
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
)

func labwcExportInspectionTool() toolDefinition {
	return toolDefinition{
		Name:        "inspect_export_dialog",
		Description: "Count visible fields and fixed HTML filter and button clues in the exact pinned export dialog. Consumes the observation; no text, image or input is returned.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("Decimal application PID from the observation."),
			"observation_id": stringProperty("Current observation ID of the pinned export dialog."),
		}, []string{"app", "observation_id"}),
	}
}

// Some bridges flatten layout wrappers in GetChildren. Require the reported
// Parent chain to lead through verified non-window containers to the enumerating node.
// Do not query names, values, or roles on an unproved chain.
func verifyExportLayoutParents(child, parent *accessible, expected atspiRef, owner int, deadline time.Time, refusedRole *int) (bool, string) {
	seen := map[atspiRef]bool{child.ref(): true}
	var wrappers []*accessible
	for {
		if !time.Now().Before(deadline) {
			return false, "ax_timeout"
		}
		if parent == nil {
			return false, "ax_parent_missing"
		}
		ref := parent.ref()
		if ref == expected {
			break
		}
		if parent.Dest != expected.Dest || seen[ref] || parent.PID() != owner {
			return false, "ax_parent_identity"
		}
		if len(wrappers) == 4 {
			return false, "ax_parent_chain_limit"
		}
		seen[ref] = true
		wrappers = append(wrappers, parent)
		parent = parent.Parent()
	}
	hiddenMenu := false
	for _, wrapper := range wrappers {
		if !time.Now().Before(deadline) {
			return false, "ax_timeout"
		}
		role := strings.ToLower(strings.TrimSpace(wrapper.RoleName()))
		switch role {
		case "filler", "grouping", "layered pane", "panel", "root pane", "scroll pane", "section", "split pane", "viewport",
			"combo box", "combo box list", "list box", "menu":
			st, err := wrapper.statesRead()
			if err != nil || st.has(stateDefunct) {
				return false, "ax_parent_state"
			}
			if !st.has(stateShowing) {
				if role != "menu" {
					return false, "ax_parent_state"
				}
				hiddenMenu = true
			}
		default:
			if refusedRole != nil {
				*refusedRole = slices.Index(atspiRoleNames[:], role)
			}
			if windowRoles[role] || role == "popup menu" {
				return false, "ax_parent_nested_window"
			}
			return false, "ax_parent_role"
		}
	}
	return hiddenMenu, ""
}

func exportLabel(name string) string {
	name = strings.ToLower(strings.TrimSpace(name))
	name = strings.TrimSpace(strings.TrimSuffix(name, ":"))
	return strings.TrimPrefix(strings.TrimPrefix(name, "&"), "~")
}

func fileNameLabel(name string) bool {
	return exportLabel(name) == "file name"
}

func exportFormatLabel(name string) bool {
	switch exportLabel(name) {
	case "file type", "file format", "save as type", "export type":
		return true
	}
	return false
}

func classifyExportTarget(value, target string) string {
	base := filepath.Base(target)
	stem := strings.TrimSuffix(base, filepath.Ext(base))
	switch value {
	case target:
		return "absolute_match"
	case base:
		return "basename_only"
	case stem:
		return "stem_only"
	case stem + ".xlsx":
		return "source_basename"
	case "":
		return "unavailable"
	default:
		return "other"
	}
}

func comboHasVerifiedFormatLabel(combo *accessible, labels map[atspiRef]bool) bool {
	if len(labels) == 0 {
		return false
	}
	var relations []struct {
		Type    uint32
		Targets []atspiRef
	}
	if combo.call(atspiPrefix+"Accessible.GetRelationSet").Store(&relations) != nil || len(relations) > 16 {
		return false
	}
	for _, relation := range relations {
		// Compare references only; do not query a target outside the checked tree.
		if relation.Type == relationLabelledBy && len(relation.Targets) == 1 && labels[relation.Targets[0]] {
			return true
		}
	}
	return false
}

func exportFormatGeometry(dialog, control *frame) string {
	if dialog == nil || control == nil || dialog.X != 0 || dialog.Y != 0 || dialog.Width <= 0 || dialog.Height <= 0 ||
		dialog.Width > 8192 || dialog.Height > 8192 || control.X < 0 || control.Y < 0 ||
		control.Width <= 0 || control.Height <= 0 || control.X+control.Width > dialog.Width || control.Y+control.Height > dialog.Height {
		return ""
	}
	if control.Width == dialog.Width && control.Height == dialog.Height {
		return ""
	}
	coords := []float64{control.X, control.Y, control.Width, control.Height, dialog.Width, dialog.Height}
	fields := make([]string, len(coords))
	for i, n := range coords {
		fields[i] = strconv.Itoa(int(n))
	}
	return strings.Join(fields, ",")
}

func readExportDialog(window *accessible, owner int, deadline time.Time, refusedRole *int) (map[string]string, string) {
	return readExportDialogWithTarget(window, owner, deadline, refusedRole, "")
}

func readExportDialogWithTarget(window *accessible, owner int, deadline time.Time, refusedRole *int, target string) (map[string]string, string) {
	return readExportDialogWithAnchor(window, owner, deadline, refusedRole, target, nil)
}

func readExportDialogWithAnchor(window *accessible, owner int, deadline time.Time, refusedRole *int, target string, anchor *exportNameAnchor) (map[string]string, string) {
	if role := strings.ToLower(strings.TrimSpace(window.RoleName())); role != "dialog" && role != "file chooser" {
		return nil, "window_role"
	}
	var hints = map[string]int{
		"visible_controls": 0, "combo_boxes": 0, "editable_entries": 0,
		"html_calc_labels": 0, "export_buttons": 0, "cancel_buttons": 0, "skipped_directory_lists": 0,
		"verified_layout_links":     0,
		"skipped_hidden_menu_links": 0,
		"format_combo_candidates":   0,
		"format_combo_focused":      0,
		"format_combo_expandable":   0,
		"format_combo_expanded":     0,
	}
	labels := map[atspiRef]bool{}
	nameLabels := map[atspiRef]bool{}
	type visibleCombo struct {
		node  *accessible
		state stateSet
	}
	var combos, entries []visibleCombo
	var extensions, checkedExtensions int
	reason := walkObservedAXScopedRefusal(window, owner, deadline, 160, 14, func(node *accessible, role string, state stateSet) bool {
		if !state.has(stateShowing) {
			return true
		}
		hints["visible_controls"]++
		switch role {
		case "combo box", "combo box list":
			hints["combo_boxes"]++
			if state.has(stateEnabled) && state.has(stateSensitive) {
				combos = append(combos, visibleCombo{node, state})
			}
		case "label":
			name := node.Name()
			if exportFormatLabel(name) {
				labels[node.ref()] = true
			}
			if target != "" && fileNameLabel(name) {
				nameLabels[node.ref()] = true
			}
		case "entry", "text":
			if state.has(stateEditable) && !state.has(stateReadOnly) {
				hints["editable_entries"]++
				if target != "" && state.has(stateEnabled) && state.has(stateSensitive) {
					entries = append(entries, visibleCombo{node, state})
				}
			}
		case "check box":
			if target != "" && state.has(stateEnabled) && state.has(stateSensitive) &&
				exportLabel(node.Name()) == "automatic file name extension" {
				extensions++
				if state.has(stateChecked) {
					checkedExtensions++
				}
			}
		case "list item", "menu item", "radio button":
			name := strings.ToLower(strings.TrimSpace(node.Name()))
			if name == "html document (calc)" || name == "html (starcalc)" {
				hints["html_calc_labels"]++
			}
		case "push button", "button":
			if !state.has(stateEnabled) || !state.has(stateSensitive) {
				break
			}
			switch strings.ToLower(strings.TrimSpace(node.Name())) {
			case "export", "save":
				hints["export_buttons"]++
			case "cancel":
				hints["cancel_buttons"]++
			}
		}
		return true
	}, func(role string) bool {
		// File listings are not format selectors. Keep list boxes and menu items in scope.
		switch role {
		case "directory pane", "tree", "tree table", "table":
			hints["skipped_directory_lists"]++
			return true
		}
		return false
	}, func(child, parent *accessible, expected atspiRef) (bool, string) {
		if hints["verified_layout_links"]+hints["skipped_hidden_menu_links"] >= 8 {
			return false, "ax_parent_chain_limit"
		}
		skip, reason := verifyExportLayoutParents(child, parent, expected, owner, deadline, refusedRole)
		if reason == "" {
			if skip {
				hints["skipped_hidden_menu_links"]++
			} else {
				hints["verified_layout_links"]++
			}
		}
		return skip, reason
	}, false)
	if reason != "" {
		return nil, reason
	}
	if hints["visible_controls"] == 0 {
		return nil, "no_visible_controls"
	}
	if target != "" {
		var named, adjacent []visibleCombo
		var dialog *frame
		if anchor != nil {
			dialog = window.extentsIn(coordTypeWindow)
		}
		if len(entries) <= 16 {
			for _, entry := range entries {
				if !time.Now().Before(deadline) {
					return nil, "ax_timeout"
				}
				if fileNameLabel(entry.node.Name()) || comboHasVerifiedFormatLabel(entry.node, nameLabels) {
					named = append(named, entry)
				}
				if anchor != nil && anchor.matches(dialog, entry.node.extentsIn(coordTypeWindow)) {
					adjacent = append(adjacent, entry)
				}
			}
		}
		if anchor != nil {
			switch {
			case len(named) == 0:
				named = adjacent
			case len(named) == 1:
				if len(adjacent) != 1 || adjacent[0].node.ref() != named[0].node.ref() {
					named = nil
				}
			}
		}
		value, focused := "unavailable", false
		bounds := ""
		if len(named) == 1 && time.Now().Before(deadline) {
			entry := named[0]
			focused = entry.state.has(stateFocused)
			if anchor != nil {
				geometry := entry.node.extentsIn(coordTypeWindow)
				if !anchor.matches(dialog, geometry) {
					return nil, "filename_geometry_changed"
				}
				bounds = exportFormatGeometry(dialog, geometry)
			}
			if n := entry.node.CharacterCount(); n > 0 && n <= 512 {
				value = classifyExportTarget(entry.node.Text(0, n), target)
			}
		}
		if !time.Now().Before(deadline) {
			return nil, "ax_timeout"
		}
		result := map[string]string{
			"file_name_candidates": strconv.Itoa(len(named)), "file_name_focused": strconv.FormatBool(focused),
			"target_input": value, "auto_extension_candidates": strconv.Itoa(extensions),
			"auto_extension_checked": strconv.Itoa(checkedExtensions), "save_buttons": strconv.Itoa(hints["export_buttons"]),
		}
		if bounds != "" {
			result["file_name_bounds"] = bounds
		}
		return result, ""
	}
	var matches []*accessible
	if len(combos) <= 16 {
		for _, combo := range combos {
			if !time.Now().Before(deadline) {
				return nil, "ax_timeout"
			}
			if exportFormatLabel(combo.node.Name()) || comboHasVerifiedFormatLabel(combo.node, labels) {
				matches = append(matches, combo.node)
				if combo.state.has(stateFocused) {
					hints["format_combo_focused"]++
				}
				if combo.state.has(stateExpandable) {
					hints["format_combo_expandable"]++
				}
				if combo.state.has(stateExpanded) {
					hints["format_combo_expanded"]++
				}
			}
		}
	}
	hints["format_combo_candidates"] = len(matches)
	result := make(map[string]string, len(hints))
	for key, count := range hints {
		result[key] = strconv.Itoa(count)
	}
	if len(matches) == 1 && time.Now().Before(deadline) {
		bounds := exportFormatGeometry(window.extentsIn(coordTypeWindow), matches[0].extentsIn(coordTypeWindow))
		if bounds != "" {
			result["format_combo_bounds"] = bounds
		}
	}
	if !time.Now().Before(deadline) {
		return nil, "ax_timeout"
	}
	return result, ""
}

func (service *service) inspectExportDialog(args map[string]any) toolCallResult {
	refusedRole := 0
	result, reason := service.inspectObservedAXReport(args, func(window *accessible, owner int, deadline time.Time) (map[string]string, string) {
		return readExportDialog(window, owner, deadline, &refusedRole)
	})
	if result.IsError {
		result = textResult("The observed export dialog could not be inspected. No input sent.", true)
		detail := map[string]string{"inspection_refusal": reason}
		if refusedRole > 0 {
			detail["refused_parent_role_id"] = strconv.Itoa(refusedRole)
		}
		result.StructuredContent = detail
		return result
	}
	result.Content = textResult("Read-only export dialog inspection completed. No input sent.", false).Content
	return result
}
