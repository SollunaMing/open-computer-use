package main

import (
	"encoding/binary"
	"errors"
	"strconv"
	"time"
)

func labwcDropTools() []toolDefinition {
	fields := map[string]any{"app": stringProperty("Observed PID"), "observation_id": stringProperty("One-use observation")}
	prepare := toolDefinition{Name: "prepare_drop", Annotations: defaultAnnotations(),
		Description: "Reserve an inactive observed destination only for the next cross-window drag. No input. Original expiry applies.",
		InputSchema: objectSchema(fields, []string{"app", "observation_id"})}
	return []toolDefinition{prepare, {Name: "drag_between", Annotations: defaultAnnotations(),
		Description: "Request native copy drag from a freshly observed focused source to a reserved window in a different process. Verify the effect; never replay uncertain input.",
		InputSchema: objectSchema(map[string]any{"app": fields["app"], "observation_id": fields["observation_id"],
			"target_app": stringProperty("Reserved PID"), "target_observation_id": stringProperty("Reserved destination observation"),
			"focus_destination": map[string]any{"type": "boolean", "description": "Request focus on the recipient after accepted copy, without raising it. Verify separately."},
			"from_x":            integerProperty("Source image X"), "from_y": integerProperty("Source image Y"),
			"to_x": integerProperty("Destination image X"), "to_y": integerProperty("Destination image Y"),
		}, []string{"app", "observation_id", "target_app", "target_observation_id", "from_x", "from_y", "to_x", "to_y"})}}
}

func (s *service) observedDrop(tool string, args map[string]any) toolCallResult {
	app, _ := args["app"].(string)
	id, _ := args["observation_id"].(string)
	invalid := textResult("Expected distinct observed source and reserved destination; no drag sent.", true)
	l := s.labwc
	if l == nil || l.click == nil || l.popup != nil || actionReadBackEnabled() {
		return invalid
	}
	dst := l.drop
	l.drop = nil
	prepare := tool == "prepare_drop"
	focus, hasFocus := args["focus_destination"]
	count := 8
	if hasFocus {
		if _, ok := focus.(bool); !ok || prepare {
			return invalid
		}
		count++
	}
	if app == "" || id == "" || (prepare && len(args) != 2) || (!prepare && len(args) != count) {
		return invalid
	}
	snap := s.currentSnapshot(app)
	obs, err := l.takeObservation(snap, id)
	if err == nil {
		err = verifyObservedTarget(obs, snap)
	}
	if err != nil {
		return observedActionFailure(tool, app, id, err)
	}
	if obs.activated == prepare || strconv.Itoa(obs.owner) != app || obs.token == (labwcObservationToken{}) {
		return invalid
	}
	var buf [52]byte
	packet := buf[:20]
	copy(packet, "LBZ1")
	copy(packet[4:], obs.token[:])
	if !prepare {
		target, _ := args["target_app"].(string)
		tid, _ := args["target_observation_id"].(string)
		if dst == nil || target == app || target != strconv.Itoa(dst.owner) || tid == "" || tid == id || tid != dst.id || dst.activated ||
			dst.view == obs.view || dst.instance != obs.instance || dst.token == obs.token || dst.token == (labwcObservationToken{}) {
			return invalid
		}
		if !time.Now().Before(dst.expires) || verifyObservedTarget(dst, s.currentSnapshot(target)) != nil {
			return observedActionFailure(tool, app, id, refusal(codeStale, "destination changed; no drag sent"))
		}
		packet = buf[:]
		copy(packet, "LBX1")
		if focus == true {
			copy(packet, "LBX2")
		}
		copy(packet[20:], dst.token[:])
		limits := [4]int{obs.content.Width, obs.content.Height, dst.content.Width, dst.content.Height}
		for i, key := range []string{"from_x", "from_y", "to_x", "to_y"} {
			v, ok := labwcScrollInteger(args[key])
			if !ok || v < 0 || v >= limits[i] {
				return invalid
			}
			binary.LittleEndian.PutUint32(packet[36+4*i:], uint32(v))
		}
	}
	if checkLabwcChannelIdentity(l.click, obs.instance) != nil {
		_ = l.click.Close()
		return textResult("Drop channel identity not confirmed; no drag sent.", true)
	}
	err = exchangeLabwcPointer(l.click, packet, tool, "endpoint")
	if err != nil {
		var failure *toolError
		if errors.As(err, &failure) && failure.delivery == deliveryUncertain {
			_ = l.click.Close()
		}
		return observedActionFailure(tool, app, id, err)
	}
	if prepare {
		l.drop = obs
		return textResult("Drop destination reserved; no input sent.", false)
	}
	for _, frame := range []*appSnapshot{snap, s.currentSnapshot(strconv.Itoa(dst.owner))} {
		frame.ScreenshotPNGBase64 = ""
		frame.ScreenshotUnavailable = "observe again after drag"
	}
	return textResult("Targeted drag_between queued; application effect unverified.", false)
}
