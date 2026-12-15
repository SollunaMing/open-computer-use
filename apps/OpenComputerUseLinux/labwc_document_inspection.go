package main

import (
	"net/url"
	"os"
	"path"
	"strconv"
	"strings"
	"time"
)

func labwcDocumentInspectionTool() toolDefinition {
	return toolDefinition{
		Name:        "inspect_window_document",
		Description: "Check whether the unique visible web document in an exact active labwc window matches an expected local HTML URL. Returns no URL, image, or input credential.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("Positive decimal application PID."),
			"compositor_pid": stringProperty("Positive decimal PID of the controlled compositor."),
			"view_id":        stringProperty("Unsigned decimal view ID, including zero."),
			"expected_url":   stringProperty("Exact local file URL of the expected HTML document."),
		}, []string{"app", "compositor_pid", "view_id", "expected_url"}),
	}
}

func validLocalHTMLURL(raw string) bool {
	if len(raw) > 1024 || !strings.HasPrefix(raw, "file:///") {
		return false
	}
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "file" || u.Host != "" || u.User != nil || u.Opaque != "" ||
		u.RawQuery != "" || u.ForceQuery || strings.Contains(raw, "#") || path.Clean(u.Path) != u.Path {
		return false
	}
	for _, r := range u.Path {
		if r < 32 || r == 127 {
			return false
		}
	}
	return path.Ext(u.Path) == ".html" || path.Ext(u.Path) == ".htm"
}

func matchingDocumentURL(attrs map[string]string, expected string) bool {
	matched := false
	for _, key := range []string{"DocURL", "URI", "url"} {
		if value := attrs[key]; value != "" {
			if value != expected {
				return false
			}
			matched = true
		}
	}
	return matched
}

func inspectBoundWebDocument(window *accessible, owner int, expected string, deadline time.Time) (int, bool, string) {
	count, document, status := findBoundWebDocument(window, owner, expected, deadline)
	return count, document != nil, status
}

func findBoundWebDocument(window *accessible, owner int, expected string, deadline time.Time) (int, *accessible, string) {
	count, status := 0, "no_document"
	var matched *accessible
	reason := walkObservedAXScopedRefusal(window, owner, deadline, 128, 12,
		func(n *accessible, role string, st stateSet) bool {
			if role == "document web" && st.has(stateShowing) {
				count++
				if count > 1 {
					status = "document_ambiguous"
					return false
				}
				if !hasInterface(n.Interfaces(), "Document") {
					status = "document_interface_unavailable"
					return false
				}
				var attrs map[string]string
				if n.call(atspiPrefix+"Document.GetAttributes").Store(&attrs) != nil {
					status = "document_attributes_unavailable"
					return false
				}
				switch {
				case matchingDocumentURL(attrs, expected):
					status = "matched"
					matched = n
				case attrs["DocURL"] == "" && attrs["URI"] == "" && attrs["url"] == "":
					status = "document_url_missing"
				default:
					status = "document_url_mismatch"
				}
			}
			return true
		}, func(role string) bool { return role == "document web" }, nil, true)
	if reason == "ax_visitor_refused" {
		return 0, nil, status
	}
	if reason != "" {
		return 0, nil, reason
	}
	return count, matched, status
}

func (s *service) inspectPinnedWindow(args map[string]any, expectedArgs int, read func(*accessible, int, time.Time) map[string]string) toolCallResult {
	failed := textResult("Pinned document could not be verified. No input sent.", true)
	if s.labwc == nil || actionReadBackEnabled() || !isWaylandSession() || os.Getenv("LABWC_COMPUTER_USE_VIEWS_PATH") != "" {
		return failed
	}
	owner, ownerOK := labwcPinNumber(args["app"], 31)
	instance, instanceOK := labwcPinNumber(args["compositor_pid"], 31)
	view, viewOK := labwcPinNumber(args["view_id"], 64)
	if len(args) != expectedArgs || !ownerOK || owner == 0 || !instanceOK || instance == 0 || !viewOK {
		return failed
	}
	s.labwc.active, s.labwc.popup = nil, nil
	client, err := atspiForRequest()
	if err != nil {
		return failed
	}
	app, err := resolveApp(client, strconv.Itoa(int(owner)))
	if err != nil || app.pid != int(owner) {
		return failed
	}
	pin := labwcWindowPin{app: int(owner), compositor: int(instance), view: view}
	doc, err := readLabwcViews()
	if err != nil {
		return failed
	}
	before := pin.viewFrom(doc)
	if before == nil || !before.Activated {
		return failed
	}
	window := pin.accessibleFrom(app, doc)
	if window == nil {
		return failed
	}
	evidence := read(window, app.pid, time.Now().Add(800*time.Millisecond))
	afterPID, after, err := controlledLabwcView(window)
	if evidence == nil || err != nil || !pin.matches(app.pid, afterPID, after) || !after.Activated ||
		after.Title != before.Title || after.Content != before.Content {
		return failed
	}
	result := textResult("Read-only pinned document check completed. No input sent.", false)
	result.StructuredContent = evidence
	return result
}

func (s *service) inspectWindowDocument(args map[string]any) toolCallResult {
	expected := optionalString(args, "expected_url")
	if !validLocalHTMLURL(expected) {
		return textResult("Pinned document could not be verified. No input sent.", true)
	}
	return s.inspectPinnedWindow(args, 4, func(window *accessible, owner int, deadline time.Time) map[string]string {
		count, matched, status := inspectBoundWebDocument(window, owner, expected, deadline)
		return map[string]string{
			"visible_documents": strconv.Itoa(count), "expected_url_matches": strconv.FormatBool(matched), "document_status": status,
		}
	})
}
