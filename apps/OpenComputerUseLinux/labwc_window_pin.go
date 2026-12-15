package main

import (
	"strconv"
	"time"
)

// All three values come from the trusted launcher, never the model. The view
// number is local to one compositor and may exceed JSON's exact integer range.
type labwcWindowPin struct {
	app        int
	compositor int
	view       uint64
}

func (p labwcWindowPin) matches(app, compositor int, view labwcView) bool {
	return p.app == app && p.app == view.PID && p.compositor == compositor && p.view == view.ID
}

func (p labwcWindowPin) viewFrom(doc *labwcViewsDocument) *labwcView {
	if doc == nil || doc.PID != p.compositor {
		return nil
	}
	var selected *labwcView
	for i := range doc.Views {
		v := &doc.Views[i]
		if v.ID == p.view {
			if selected != nil || v.PID != p.app || v.Title == "" || v.Type != "xdg_shell" ||
				!v.Visible || v.Minimized || v.Shaded {
				return nil
			}
			selected = v
		}
	}
	if selected == nil || findLabwcView(doc, selected.Title, "", p.app) != selected {
		return nil
	}
	return selected
}

func (p labwcWindowPin) accessibleFrom(app appInfo, doc *labwcViewsDocument) *accessible {
	view := p.viewFrom(doc)
	if view == nil || app.pid != p.app || app.node == nil {
		return nil
	}
	// An active AX dialog is not necessarily a separate Wayland toplevel.
	// Match the pinned view, not whichever AX window is currently active.
	var match *accessible
	for _, child := range app.node.Children() {
		if child.PID() != p.app || child.Name() != view.Title || !isTopLevel(child, child.States()) {
			continue
		}
		if match != nil {
			return nil
		}
		match = child
	}
	return match
}

func labwcPinTool() toolDefinition {
	return toolDefinition{
		Name:        "observe_window",
		Description: "Capture only the specified native labwc window. Requires the launcher's exact PID and view identifiers. No AX tree or automatic window switching.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("Positive decimal application PID."),
			"compositor_pid": stringProperty("Positive decimal PID of the controlled compositor."),
			"view_id":        stringProperty("Unsigned decimal view ID from that compositor, including zero."),
		}, []string{"app", "compositor_pid", "view_id"}),
	}
}

func labwcPinNumber(value any, bits int) (uint64, bool) {
	text, ok := value.(string)
	if !ok || text == "" {
		return 0, false
	}
	n, err := strconv.ParseUint(text, 10, bits)
	return n, err == nil && strconv.FormatUint(n, 10) == text
}

func pinnedCaptureRefusal(upstream toolCallResult) toolCallResult {
	result := textResult("The pinned window could not be verified. No image returned.", true)
	reason := "verification_failed"
	if !upstream.IsError {
		reason = "capture_postcondition_failed"
	}
	if upstream.IsError && len(upstream.Content) == 1 && upstream.Content[0].Type == "text" {
		switch upstream.Content[0].Text {
		case "pinned app could not be resolved on accessibility bus":
			reason = "app_resolution_failed"
		case "pinned app unavailable", "pinned window unavailable", "pinned window mismatch before capture",
			"no verified labwc window", "labwc capture requires the exact window title and owner PID",
			"no unique visible native labwc window matches the selected window", "duplicate view ID in labwc snapshot":
			reason = "target_unverified"
		case errLabwcPixelsUnavailable.Error():
			reason = "pixels_unavailable"
		case "window geometry changed during observation; read the window again", "labwc capture dimensions exceed the pixel limit":
			reason = "geometry_unavailable"
		case "labwc capture request failed", "invalid labwc capture reply", "labwc capture reply does not match the authorized window":
			reason = "capture_channel_rejected"
		}
	}
	result.StructuredContent = map[string]string{"code": "PINNED_CAPTURE_UNAVAILABLE", "reason": reason}
	return result
}

func (s *service) observeWindow(args map[string]any) toolCallResult {
	if s.labwc == nil || actionReadBackEnabled() {
		return textResult("observe_window requires controlled labwc with action read-back disabled.", true)
	}
	s.labwc.active = nil
	appID, appOK := labwcPinNumber(args["app"], 31)
	instance, instanceOK := labwcPinNumber(args["compositor_pid"], 31)
	view, viewOK := labwcPinNumber(args["view_id"], 64)
	if len(args) != 3 || !appOK || appID == 0 || !instanceOK || instance == 0 || !viewOK {
		return textResult("Expected positive app and compositor_pid plus unsigned view_id, all as decimal strings.", true)
	}
	pin := labwcWindowPin{app: int(appID), compositor: int(instance), view: view}
	app := strconv.Itoa(pin.app)
	prior := s.currentSnapshot(app)
	includeAX := false
	snap, result := s.refreshSnapshot(app, linuxRequest{Tool: "get_app_state", App: app, IncludeAX: &includeAX, pin: &pin})
	obs := s.labwc.active
	if result.IsError || snap == nil || obs == nil || obs.id == "" || obs.id != snap.observationID ||
		obs.window != snap.window || obs.instance != pin.compositor || obs.view != pin.view ||
		obs.owner != pin.app || snap.App.PID != pin.app || snap.screenshotCoordinateError() != "" ||
		*snap.WindowBounds != labwcContentFrame(obs.content) || !time.Now().Before(obs.expires) {
		s.labwc.active = nil
		for alias, cached := range s.snapshots {
			if cached == prior || cached == snap {
				delete(s.snapshots, alias)
			}
		}
		return pinnedCaptureRefusal(result)
	}
	return snap.result()
}
