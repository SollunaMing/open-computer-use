package main

import (
	"os"
	"strconv"
	"strings"
	"time"
)

func labwcDialogInspectionTool() toolDefinition {
	return toolDefinition{
		Name:        "inspect_sheet_dialog",
		Description: "Read fixed English Calc sheet naming clues from the exact, currently active observed window. Consumes the observation; no image or input is sent.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("Decimal application PID from the observation."),
			"observation_id": stringProperty("Current observation ID of the pinned dialog."),
		}, []string{"app", "observation_id"}),
	}
}

type sheetDialogHints struct {
	NameTitle           bool `json:"name_title"`
	EditableEntries     int  `json:"editable_entries"`
	FocusedSheet2Fields int  `json:"focused_sheet2_fields"`
	OKButtons           int  `json:"ok_buttons"`
	CancelButtons       int  `json:"cancel_buttons"`
}

func (s *service) inspectSheetDialog(args map[string]any) toolCallResult {
	result := s.inspectObservedAX(args, func(window *accessible, owner int, deadline time.Time) map[string]string {
		hints, ok := readSheetDialog(window, owner, deadline)
		if !ok {
			return nil
		}
		return map[string]string{
			"name_title": strconv.FormatBool(hints.NameTitle), "editable_entries": strconv.Itoa(hints.EditableEntries),
			"focused_sheet2_fields": strconv.Itoa(hints.FocusedSheet2Fields),
			"ok_buttons":            strconv.Itoa(hints.OKButtons), "cancel_buttons": strconv.Itoa(hints.CancelButtons),
		}
	})
	if result.IsError {
		return textResult("The observed dialog could not be inspected. No input sent.", true)
	}
	result.Content = textResult("Read-only sheet dialog inspection completed. No input sent.", false).Content
	return result
}

func (s *service) inspectObservedAX(args map[string]any, read func(*accessible, int, time.Time) map[string]string) toolCallResult {
	result, _ := s.inspectObservedAXReport(args, func(window *accessible, owner int, deadline time.Time) (map[string]string, string) {
		return read(window, owner, deadline), ""
	})
	return result
}

// Refusal codes are fixed stage identifiers, not backend error messages.
func (s *service) inspectObservedAXReport(args map[string]any, read func(*accessible, int, time.Time) (map[string]string, string)) (toolCallResult, string) {
	failed := textResult("The observed window could not be inspected. No input sent.", true)
	if s.labwc == nil || actionReadBackEnabled() || os.Getenv("LABWC_COMPUTER_USE_VIEWS_PATH") != "" {
		return failed, "inspection_unavailable"
	}
	app, id := optionalString(args, "app"), optionalString(args, "observation_id")
	obs := s.labwc.active
	if len(args) != 2 || obs == nil || app != strconv.Itoa(obs.owner) || id == "" || id != obs.id {
		return failed, "observation_mismatch"
	}
	// A matched request cannot leave a live input capability behind, even on refusal.
	s.labwc.active = nil
	if !obs.activated || !time.Now().Before(obs.expires) || !isWaylandSession() {
		return failed, "observation_inactive_or_expired"
	}
	client, err := atspiForRequest()
	if err != nil {
		return failed, "atspi_unavailable"
	}
	window := client.node(obs.window.Dest, obs.window.Path)
	verify := func() bool {
		pid, view, err := controlledLabwcView(window)
		return err == nil && obs.matchesView(window.ref(), pid, view)
	}
	if !verify() {
		return failed, "binding_before"
	}
	hints, reason := read(window, obs.owner, time.Now().Add(800*time.Millisecond))
	if hints == nil {
		if reason == "" {
			reason = "no_hints"
		}
		return failed, reason
	}
	if !verify() {
		return failed, "binding_after"
	}
	if !time.Now().Before(obs.expires) {
		return failed, "expired_after"
	}
	result := textResult("Read-only window inspection completed. No input sent.", false)
	result.StructuredContent = hints
	return result, ""
}

func readSheetDialog(window *accessible, owner int, deadline time.Time) (sheetDialogHints, bool) {
	var hints sheetDialogHints
	if window.RoleName() != "dialog" {
		return hints, false
	}
	hints.NameTitle = strings.EqualFold(strings.TrimSpace(window.Name()), "Name")
	ok := walkObservedAX(window, owner, deadline, 48, 7, func(n *accessible, role string, st stateSet) bool {
		enabled := st.has(stateEnabled) && st.has(stateSensitive)
		switch role {
		case passwordRole:
			return false
		case "entry", "text":
			if enabled && st.has(stateEditable) && !st.has(stateReadOnly) {
				hints.EditableEntries++
				if st.has(stateFocused) && n.CharacterCount() == 6 && n.Text(0, 6) == "Sheet2" {
					hints.FocusedSheet2Fields++
				}
			}
		case "push button", "button":
			if enabled {
				switch strings.ToLower(strings.TrimSpace(n.Name())) {
				case "ok":
					hints.OKButtons++
				case "cancel":
					hints.CancelButtons++
				}
			}
		}
		return true
	})
	return hints, ok
}

func walkObservedAX(window *accessible, owner int, deadline time.Time, maxNodes, maxDepth int,
	inspect func(*accessible, string, stateSet) bool) bool {
	return walkObservedAXRefusal(window, owner, deadline, maxNodes, maxDepth, inspect) == ""
}

func walkObservedAXRefusal(window *accessible, owner int, deadline time.Time, maxNodes, maxDepth int,
	inspect func(*accessible, string, stateSet) bool) string {
	return walkObservedAXScopedRefusal(window, owner, deadline, maxNodes, maxDepth, inspect, nil, nil, false)
}

func walkObservedAXScopedRefusal(window *accessible, owner int, deadline time.Time, maxNodes, maxDepth int,
	inspect func(*accessible, string, stateSet) bool, skipChildren func(string) bool,
	verifyParent func(child, parent *accessible, expected atspiRef) (skip bool, refusal string), skipNestedWindows bool) string {
	return walkObservedAXWithNested(window, owner, deadline, maxNodes, maxDepth, inspect, skipChildren, verifyParent, skipNestedWindows, nil)
}

func walkObservedAXWithNested(window *accessible, owner int, deadline time.Time, maxNodes, maxDepth int,
	inspect func(*accessible, string, stateSet) bool, skipChildren func(string) bool,
	verifyParent func(child, parent *accessible, expected atspiRef) (skip bool, refusal string), skipNestedWindows bool,
	visitDialog func(*accessible, stateSet)) string {
	type visit struct {
		node   *accessible
		parent atspiRef
		depth  int
	}
	queue := []visit{{node: window}}
	seen := map[atspiRef]bool{}
	for len(queue) > 0 {
		item := queue[0]
		queue = queue[1:]
		n := item.node
		if !time.Now().Before(deadline) {
			return "ax_timeout"
		}
		if item.depth > maxDepth || len(seen) >= maxNodes {
			return "ax_budget"
		}
		if n == nil || n.Dest != window.Dest || seen[n.ref()] || n.PID() != owner {
			return "ax_identity"
		}
		seen[n.ref()] = true
		if item.depth != 0 {
			parent := n.Parent()
			if parent == nil || parent.ref() != item.parent {
				if verifyParent == nil {
					return "ax_parent"
				}
				skip, reason := verifyParent(n, parent, item.parent)
				if reason != "" {
					return reason
				}
				if skip {
					continue
				}
			}
		}
		role := strings.ToLower(n.RoleName())
		nestedWindow := item.depth > 0 && windowRoles[role]
		if nestedWindow && skipNestedWindows && (visitDialog == nil || role != "dialog") {
			continue
		}
		st, err := n.statesRead()
		// isTopLevel is for application children; ordinary widgets have extents too.
		if err != nil || role == "" || st.has(stateDefunct) {
			return "ax_node_state"
		}
		if nestedWindow {
			if skipNestedWindows {
				if st.has(stateShowing) {
					visitDialog(n, st)
				}
				continue
			}
			return "ax_nested_window"
		}
		if item.depth > 0 && !st.has(stateShowing) {
			continue
		}
		if !inspect(n, role, st) {
			return "ax_visitor_refused"
		}
		if item.depth > 0 && skipChildren != nil && skipChildren(role) {
			continue
		}
		value, err := n.prop("Accessible", "ChildCount")
		if err != nil {
			return "ax_children"
		}
		count := variantInt(value)
		if count < 0 {
			return "ax_children"
		}
		if count > maxNodes-len(seen)-len(queue) {
			return "ax_budget"
		}
		kids, _, truncated := n.childrenOf(count)
		if truncated || len(kids) != count {
			return "ax_children"
		}
		for _, child := range kids {
			queue = append(queue, visit{child, n.ref(), item.depth + 1})
		}
	}
	if !time.Now().Before(deadline) {
		return "ax_timeout"
	}
	return ""
}
