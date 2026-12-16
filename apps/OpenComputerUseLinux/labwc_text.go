package main

import (
	"errors"
	"unicode"
	"unicode/utf8"
)

func labwcTextTool() toolDefinition {
	return toolDefinition{Name: "commit_text", Annotations: defaultAnnotations(),
		Description: "Commit one printable UTF-8 string (1–1024 bytes) to the focused Wayland text-input-v3 editor in the observed window. Never uses clipboard or key emulation. Verify the effect separately.",
		InputSchema: objectSchema(map[string]any{
			"app": stringProperty("Observed app PID"), "observation_id": stringProperty("Fresh single-use window observation"),
			"text": stringProperty("Literal text, not a key combination"),
		}, []string{"app", "observation_id", "text"})}
}

func (s *service) commitObservedText(args map[string]any) toolCallResult {
	app, _ := args["app"].(string)
	id, _ := args["observation_id"].(string)
	text, _ := args["text"].(string)
	if len(args) != 3 || app == "" || id == "" || len(text) == 0 || len(text) > 1024 {
		return textResult("Expected app, observation_id and 1–1024 bytes of text.", true)
	}
	for _, r := range text {
		if !unicode.IsPrint(r) || r == utf8.RuneError {
			return textResult("Expected printable UTF-8 text.", true)
		}
	}
	if s.labwc == nil || s.labwc.keyboard == nil || actionReadBackEnabled() || s.labwc.popup != nil {
		return textResult("Controlled text channel unavailable; no text sent.", true)
	}
	snapshot := s.currentSnapshot(app)
	obs, err := s.labwc.takeObservation(snapshot, id)
	if err == nil {
		err = verifyObservedTarget(obs, snapshot)
	}
	if err != nil {
		return observedActionFailure("commit_text", app, id, err)
	}
	if !obs.activated || obs.token == (labwcObservationToken{}) {
		return textResult("Focused window observation required; no text sent.", true)
	}
	conn := s.labwc.keyboard
	if err := checkLabwcChannelIdentity(conn, obs.instance); err != nil {
		_ = conn.Close()
		return textResult("Keyboard identity not confirmed; no text sent.", true)
	}
	packet := make([]byte, 20+len(text))
	copy(packet, "LBT1")
	copy(packet[4:20], obs.token[:])
	copy(packet[20:], text)
	err = exchangeLabwcKeyboard(conn, packet, true)
	var failure *toolError
	if errors.As(err, &failure) && failure.delivery == deliveryUncertain {
		_ = conn.Close()
	}
	if err != nil {
		return observedActionFailure("commit_text", app, id, err)
	}
	snapshot.ScreenshotPNGBase64 = ""
	snapshot.ScreenshotUnavailable = "observe again after text input"
	return textResult("Targeted text queued; application effect unverified.", false)
}
