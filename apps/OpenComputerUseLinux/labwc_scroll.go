package main

// Observation-bound wheel scrolling in a controlled labwc session.
//
// A scroll reuses the pointer channel and the same one-use observation as
// drag. It validates six strict arguments, consumes the bound screenshot
// observation, rechecks that the snapshot and the live compositor view still
// describe the observed window, and then sends one 36-byte LBW1 request:
// the tag, the compositor-issued token, content-local integer x/y, the axis
// (0 vertical, 1 horizontal) and the signed steps (negative up/left, positive
// down/right). The tool never reads back after the action and never retries an
// uncertain delivery; only a confirmed non-delivery maps to the structured
// STALE refusal, so the caller can decide again without assuming an effect.
//
// This implementation is self-contained: it adds no fallback to the unbound
// scroll path, does not require the keyboard channel, and is not advertised
// outside a controlled session. A pending popup observation or a snapshot that
// is not bound to the active observation is refused before any send.

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"math"
	"net"
	"os"
	"strings"
	"time"
)

const (
	labwcScrollMinSteps           = 1
	labwcScrollMaxSteps           = 8
	labwcScrollVertical           = 0
	labwcScrollHorizontal         = 1
	labwcScrollIntegerLimit int64 = 1<<31 - 1
)

// labwcScrollTool is the controlled-session scroll schema. It replaces the
// generic element scroll definition while a labwc session is active.
func labwcScrollTool() toolDefinition {
	steps := positiveIntegerProperty("Integer wheel steps from 1 to 8.")
	steps["maximum"] = labwcScrollMaxSteps
	return toolDefinition{
		Name:        "scroll",
		Description: "Scroll at one observed pixel point of the bound labwc window. Directional wheel input only: x/y are integer content pixels and steps is 1 to 8. The one-use observation_id is consumed; no read-back and no retry after uncertain delivery.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("App used for the bound window observation (its PID in a controlled session)."),
			"observation_id": stringProperty("Required one-use observation ID from the current bound window screenshot."),
			"x":              integerProperty("Integer x coordinate in the observed window image."),
			"y":              integerProperty("Integer y coordinate in the observed window image."),
			"direction":      enumStringProperty("Wheel direction: up, down, left, or right.", []string{"up", "down", "left", "right"}),
			"steps":          steps,
		}, []string{"app", "observation_id", "x", "y", "direction", "steps"}),
	}
}

type labwcScrollAction struct {
	app           string
	observationID string
	x, y          int
	direction     string
	steps         int
	axis          int
	signedSteps   int
}

// labwcScrollInteger accepts integer JSON numbers (including json.Number) and
// integral Go values, and refuses booleans, strings, fractions and values
// outside the signed 32-bit protocol range.
func labwcScrollInteger(value any) (int, bool) {
	within := func(value int64) bool {
		return value >= -(labwcScrollIntegerLimit+1) && value <= labwcScrollIntegerLimit
	}
	switch value := value.(type) {
	case int:
		if !within(int64(value)) {
			return 0, false
		}
		return value, true
	case int64:
		if !within(value) {
			return 0, false
		}
		return int(value), true
	case float64:
		if math.IsNaN(value) || math.IsInf(value, 0) || math.Trunc(value) != value ||
			value < -float64(labwcScrollIntegerLimit+1) || value > float64(labwcScrollIntegerLimit) {
			return 0, false
		}
		return int(value), true
	case json.Number:
		integer, err := value.Int64()
		if err != nil || !within(integer) {
			return 0, false
		}
		return int(integer), true
	}
	return 0, false
}

// labwcScrollVector maps a direction and positive steps to the wire axis and
// signed steps: negative scrolls up/left, positive scrolls down/right.
func labwcScrollVector(direction string, steps int) (axis, signedSteps int, ok bool) {
	if steps < labwcScrollMinSteps || steps > labwcScrollMaxSteps {
		return 0, 0, false
	}
	switch direction {
	case "up":
		return labwcScrollVertical, -steps, true
	case "down":
		return labwcScrollVertical, steps, true
	case "left":
		return labwcScrollHorizontal, -steps, true
	case "right":
		return labwcScrollHorizontal, steps, true
	}
	return 0, 0, false
}

func parseLabwcScrollArgs(args map[string]any) (labwcScrollAction, error) {
	invalid := func(text string) (labwcScrollAction, error) {
		return labwcScrollAction{}, refusal(codeInvalidArgs, text)
	}
	keys := [...]string{"app", "observation_id", "x", "y", "direction", "steps"}
	if len(args) != len(keys) {
		return invalid("scroll requires exactly app, observation_id, x, y, direction and steps; no scroll sent")
	}
	for _, key := range keys {
		if _, present := args[key]; !present {
			return invalid("scroll requires exactly app, observation_id, x, y, direction and steps; no scroll sent")
		}
	}
	app, appOK := args["app"].(string)
	app = strings.TrimSpace(app)
	id, idOK := args["observation_id"].(string)
	if !appOK || app == "" || !idOK || strings.TrimSpace(id) == "" {
		return invalid("scroll requires nonempty app and observation_id strings; no scroll sent")
	}
	direction, directionOK := args["direction"].(string)
	if !directionOK {
		return invalid("direction must be one of up, down, left or right; no scroll sent")
	}
	steps, stepsOK := labwcScrollInteger(args["steps"])
	if !stepsOK || steps < labwcScrollMinSteps || steps > labwcScrollMaxSteps {
		return invalid("steps must be an integer from 1 to 8; no scroll sent")
	}
	axis, signedSteps, vectorOK := labwcScrollVector(direction, steps)
	if !vectorOK {
		return invalid("direction must be one of up, down, left or right; no scroll sent")
	}
	x, xOK := labwcScrollInteger(args["x"])
	y, yOK := labwcScrollInteger(args["y"])
	if !xOK || !yOK || x < 0 || y < 0 {
		return invalid("x and y must be integer pixel coordinates; no scroll sent")
	}
	return labwcScrollAction{app: app, observationID: id, x: x, y: y,
		direction: direction, steps: steps, axis: axis, signedSteps: signedSteps}, nil
}

// labwcScrollPacket is the exact 36-byte LBW1 request. x, y remain non-negative
// content-local pixels; axis is 0 for vertical and 1 for horizontal; signed
// steps are negative for up/left and positive for down/right.
func labwcScrollPacket(token labwcObservationToken, x, y, axis, signedSteps int) []byte {
	packet := make([]byte, 36)
	copy(packet[:4], "LBW1")
	copy(packet[4:20], token[:])
	binary.LittleEndian.PutUint32(packet[20:24], uint32(int32(x)))
	binary.LittleEndian.PutUint32(packet[24:28], uint32(int32(y)))
	binary.LittleEndian.PutUint32(packet[28:32], uint32(int32(axis)))
	binary.LittleEndian.PutUint32(packet[32:36], uint32(int32(signedSteps)))
	return packet
}

// sendLabwcObservedScroll sends one requested scroll on the private pointer
// channel after the compositor identity handshake. It never retries: a lost or
// invalid reply is uncertain delivery.
func sendLabwcObservedScroll(conn *net.UnixConn, compositorPID int, token labwcObservationToken, x, y, axis, signedSteps int) error {
	if conn == nil || token == (labwcObservationToken{}) {
		return refusal(codeInvalidArgs, "invalid observation; no scroll sent")
	}
	if x < 0 || y < 0 || int(int32(x)) != x || int(int32(y)) != y {
		return refusal(codeInvalidArgs, "invalid pixel coordinate; no scroll sent")
	}
	if axis != labwcScrollVertical && axis != labwcScrollHorizontal ||
		signedSteps == 0 || signedSteps < -labwcScrollMaxSteps || signedSteps > labwcScrollMaxSteps {
		return refusal(codeInvalidArgs, "invalid scroll axis or steps; no scroll sent")
	}
	if err := checkLabwcChannelIdentity(conn, compositorPID); err != nil {
		return errLabwcObservedClickIdentity
	}
	return exchangeLabwcPointer(conn, labwcScrollPacket(token, x, y, axis, signedSteps), "scroll", "point")
}

// verifyObservedTarget rechecks the bound snapshot and the live labwc view
// (the same trusted identity as drag, using the observation's recorded window,
// owner, title and view instead of re-reading AT-SPI) before any input leaves.
func verifyObservedTarget(obs *labwcToolObservation, snapshot *appSnapshot) error {
	stale := refusal(codeStale, "window or observation changed; no input sent")
	if obs == nil || snapshot == nil || obs.id == "" || obs.app.PID != snapshot.App.PID {
		return stale
	}
	if snapshot.window != obs.window || snapshot.observationID != obs.id ||
		snapshot.screenshotCoordinateError() != "" || snapshot.WindowBounds == nil ||
		*snapshot.WindowBounds != labwcContentFrame(obs.content) {
		return stale
	}
	if !isWaylandSession() || os.Getenv("LABWC_COMPUTER_USE_VIEWS_PATH") != "" ||
		obs.instance <= 0 || obs.owner <= 0 || obs.title == "" {
		return stale
	}
	doc, err := readLabwcViews()
	if err != nil || doc == nil || doc.PID != obs.instance {
		return stale
	}
	var view *labwcView
	for i := range doc.Views {
		if doc.Views[i].ID == obs.view {
			if view != nil {
				return stale // Duplicate compositor view IDs cannot identify one window.
			}
			view = &doc.Views[i]
		}
	}
	if view == nil || view.Type != "xdg_shell" || !view.Visible || view.Minimized || view.Shaded ||
		findLabwcView(doc, obs.title, "", obs.owner) != view ||
		!obs.matchesView(snapshot.window, doc.PID, *view) || !time.Now().Before(obs.expires) {
		return stale
	}
	return nil
}

// labwcScrollFailure maps a scroll error to the tool result. Only a confirmed
// STALE non-delivery carries structured content that lets the caller obtain a
// new observation; invalid arguments and every other refusal stay plain errors,
// and an uncertain delivery is never presented as safely retryable.
func labwcScrollFailure(app, observationID string, err error) toolCallResult {
	return observedActionFailure("scroll", app, observationID, err)
}

func observedActionFailure(tool, app, observationID string, err error) toolCallResult {
	var failure *toolError
	if errors.As(err, &failure) && failure.code == codeStale && failure.delivery == deliveryNotDelivered {
		result := textResult("Observation changed; no input sent.", true)
		result.StructuredContent = map[string]string{
			"code": failure.code, "delivery": failure.delivery, "tool": tool,
			"app": app, "observation_id": observationID,
		}
		return result
	}
	return textResult(err.Error(), true)
}

// scrollObserved performs one observation-bound scroll in a controlled labwc
// session. It requires action read-back to be disabled, consumes the recognized
// observation before validating coordinates or sending, rechecks the bound
// snapshot and current compositor view, and closes the pointer channel after an
// uncertain transaction so no reply can be mistaken for a later request.
func (s *service) scrollObserved(args map[string]any) toolCallResult {
	request, err := parseLabwcScrollArgs(args)
	if err != nil {
		return textResult(err.Error(), true)
	}
	if s.labwc == nil {
		return textResult("scroll requires a controlled labwc session; no scroll sent", true)
	}
	if actionReadBackEnabled() {
		return textResult("scroll requires controlled labwc with action read-back disabled; no scroll sent", true)
	}
	if s.labwc.click == nil {
		return textResult("no private labwc scroll channel; no scroll sent", true)
	}
	if s.labwc.popup != nil {
		return labwcScrollFailure(request.app, request.observationID,
			refusal(codeStale, "a popup observation is not a bound window observation; no scroll sent"))
	}
	snapshot := s.currentSnapshot(request.app)
	if snapshot == nil {
		return labwcScrollFailure(request.app, request.observationID,
			refusal(codeStateUnavailable, "No bound window observation is available for "+request.app+"; no scroll sent"))
	}
	observation, err := s.labwc.take(snapshot, request.observationID, float64(request.x), float64(request.y))
	if err != nil {
		return labwcScrollFailure(request.app, request.observationID, err)
	}
	if err := verifyObservedTarget(observation, snapshot); err != nil {
		return labwcScrollFailure(request.app, request.observationID, err)
	}
	err = sendLabwcObservedScroll(s.labwc.click, observation.instance, observation.token,
		request.x, request.y, request.axis, request.signedSteps)
	var failure *toolError
	uncertainDelivery := errors.As(err, &failure) && failure.delivery == deliveryUncertain
	if errors.Is(err, errLabwcObservedClickIdentity) || uncertainDelivery {
		// An unconfirmed or mismatched transaction must not supply a later
		// reply; closing the channel keeps the next call from reading it.
		_ = s.labwc.click.Close()
	}
	if err != nil {
		return labwcScrollFailure(request.app, request.observationID, err)
	}
	// No read-back is permitted for this path: the previous image can no longer
	// be used for coordinates, so force a new bound observation before any
	// later screenshot-coordinate action.
	if current := s.currentSnapshot(request.app); current != nil {
		current.ScreenshotPNGBase64 = ""
		current.ScreenshotUnavailable = "the screen may have changed after the last action; call get_app_state again"
	}
	return textResult("Targeted scroll queued; application effect unverified.", false)
}
