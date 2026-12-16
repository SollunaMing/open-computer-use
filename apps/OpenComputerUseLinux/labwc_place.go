package main

import (
	"encoding/binary"
	"errors"
)

func labwcPlaceTool() toolDefinition {
	return toolDefinition{Name: "place_window", Annotations: defaultAnnotations(),
		Description: "Request new content bounds in compositor layout coordinates for the observed focused floating window. Must fit the same output. Observe again to verify.",
		InputSchema: objectSchema(map[string]any{
			"app": stringProperty("Observed app PID"), "observation_id": stringProperty("Fresh single-use observation"),
			"x": integerProperty("Content left"), "y": integerProperty("Content top"),
			"width": positiveIntegerProperty("Content width, 160–8192"), "height": positiveIntegerProperty("Content height, 120–8192"),
		}, []string{"app", "observation_id", "x", "y", "width", "height"})}
}

func (s *service) placeObservedWindow(args map[string]any) toolCallResult {
	app, _ := args["app"].(string)
	id, _ := args["observation_id"].(string)
	if len(args) != 6 || app == "" || id == "" || s.labwc == nil || s.labwc.click == nil || s.labwc.popup != nil || actionReadBackEnabled() {
		return textResult("Expected controlled window observation and content bounds.", true)
	}
	var packet [36]byte
	copy(packet[:], "LBM1")
	for i, field := range []struct {
		name     string
		min, max int
	}{{"x", -32768, 32767}, {"y", -32768, 32767}, {"width", 160, 8192}, {"height", 120, 8192}} {
		v, ok := labwcScrollInteger(args[field.name])
		if !ok || v < field.min || v > field.max {
			return textResult("Invalid window bounds; no placement sent.", true)
		}
		binary.LittleEndian.PutUint32(packet[20+4*i:], uint32(v))
	}
	snapshot := s.currentSnapshot(app)
	obs, err := s.labwc.takeObservation(snapshot, id)
	if err == nil {
		err = verifyObservedTarget(obs, snapshot)
	}
	if err != nil {
		return observedActionFailure("place_window", app, id, err)
	}
	if !obs.activated || obs.token == (labwcObservationToken{}) {
		return textResult("Focused observation required; no placement sent.", true)
	}
	conn := s.labwc.click
	if err := checkLabwcChannelIdentity(conn, obs.instance); err != nil {
		_ = conn.Close()
		return textResult("Window channel identity not confirmed.", true)
	}
	copy(packet[4:20], obs.token[:])
	err = exchangeLabwcPointer(conn, packet[:], "placement", "focus")
	var failure *toolError
	if errors.As(err, &failure) && failure.delivery == deliveryUncertain {
		_ = conn.Close()
	}
	if err != nil {
		return observedActionFailure("place_window", app, id, err)
	}
	snapshot.ScreenshotPNGBase64 = ""
	snapshot.ScreenshotUnavailable = "observe again after placement"
	return textResult("Targeted placement queued; application effect unverified.", false)
}
