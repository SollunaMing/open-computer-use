package main

import "time"

func labwcReobserveTool() toolDefinition {
	return toolDefinition{
		Name:        "reobserve_window",
		Description: "After slow inference, recapture the last unconsumed screenshot's exact window. Returns a new one-use observation_id only for an unchanged image. Sends no input. On refusal get_app_state and decide again; do not retry uncertain actions.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("The app used for the last screenshot."),
			"observation_id": stringProperty("Last unused screenshot ID, even if its two-second input lifetime has elapsed."),
		}, []string{"app", "observation_id"}),
	}
}

func (o *labwcToolObservation) sameTarget(window atspiRef, instance int, view uint64, content labwcBox) bool {
	return o.window == window && o.instance == instance && o.view == view && o.content == content
}

func (o *labwcToolObservation) matchesView(window atspiRef, instance int, view labwcView) bool {
	return o.sameTarget(window, instance, view.ID, view.Content) && o.owner == view.PID &&
		o.title == view.Title && o.activated == view.Activated
}

func (s *service) reobserveWindow(app, id string) toolCallResult {
	old, prior := s.labwc.active, s.currentSnapshot(app)
	if app == "" || id == "" || old == nil || old.id != id || prior == nil || prior.observationID != id ||
		prior.window != old.window || prior.screenshotCoordinateError() != "" || *prior.WindowBounds != labwcContentFrame(old.content) {
		return textResult("No matching unused observation. Run get_app_state and decide again. No input sent.", true)
	}
	// Only the window reference survives expiry. refreshSnapshot clears active before
	// asking labwc for new pixels and a new, independently expiring private token.
	includeAX := false
	next, result := s.refreshSnapshot(app, linuxRequest{Tool: "get_app_state", App: app, IncludeAX: &includeAX, reobserve: old})
	fresh := s.labwc.active
	if result.IsError || next == nil || fresh == nil || fresh.id == "" || fresh.id == id || next.observationID != fresh.id ||
		!old.sameTarget(fresh.window, fresh.instance, fresh.view, fresh.content) || next.window != prior.window ||
		next.App != prior.App || next.WindowTitle != prior.WindowTitle || next.screenshotCoordinateError() != "" ||
		*next.WindowBounds != *prior.WindowBounds || next.ScreenshotPNGBase64 != prior.ScreenshotPNGBase64 || !time.Now().Before(fresh.expires) {
		s.labwc.active = nil
		for alias, cached := range s.snapshots {
			if cached == prior || cached == next {
				delete(s.snapshots, alias)
			}
		}
		return textResult("Window changed or recapture unavailable. Run get_app_state and decide again. No input sent.", true)
	}
	return textResult("Unchanged window image; observation_id="+fresh.id+" (one use within two seconds). No input sent.", false)
}
