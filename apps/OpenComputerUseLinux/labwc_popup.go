package main

import (
	"bytes"
	"crypto/rand"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"image/png"
	"math"
	"strconv"
	"time"
)

type labwcPopupObservation struct {
	id            string
	parent        labwcToolObservation
	token         labwcObservationToken
	width, height int
}

func labwcPopupTool() toolDefinition {
	return toolDefinition{
		Name:        "observe_window_popup",
		Description: "Read pixels of the unique directly owned popup of the last observed active window. Consumes the observation and grants no input capability.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":            stringProperty("Owner PID of the last bound window observation."),
			"observation_id": stringProperty("Unused and unexpired parent window observation."),
		}, []string{"app", "observation_id"}),
	}
}

func labwcPopupInputTools() []toolDefinition {
	observe := labwcPopupTool()
	observe.Name = "observe_window_popup_for_click"
	observe.Description = "Observe the unique directly owned popup of the last observed active window; returns a popup-only, one-use click observation. Coordinates are relative to the popup image."
	return []toolDefinition{observe, {
		Name:        "click_window_popup",
		Description: "Click the exact observed popup once. Refuses if the popup, parent, seat or point is no longer valid. Do not replay uncertain delivery.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":                  stringProperty("Owner PID of the bound popup."),
			"popup_observation_id": stringProperty("Popup-only ID from observe_window_popup_for_click."),
			"x":                    numberProperty("Integer x within the popup image."),
			"y":                    numberProperty("Integer y within the popup image."),
		}, []string{"app", "popup_observation_id", "x", "y"}),
	}}
}

func (s *service) observeWindowPopup(args map[string]any, forClick bool) toolCallResult {
	failed := textResult("The unique owned popup could not be observed. No input sent.", true)
	if s.labwc == nil || s.labwc.capture == nil || (forClick && s.labwc.click == nil) || actionReadBackEnabled() {
		return failed
	}
	obs := s.labwc.active
	if len(args) != 2 || obs == nil || obs.id == "" || optionalString(args, "observation_id") != obs.id ||
		optionalString(args, "app") != strconv.Itoa(obs.owner) {
		return failed
	}
	s.labwc.active = nil
	s.labwc.popup = nil
	if !obs.activated || !time.Now().Before(obs.expires) {
		return failed
	}
	client, err := atspiForRequest()
	if err != nil {
		return failed
	}
	window := client.node(obs.window.Dest, obs.window.Path)
	check := func() bool {
		pid, view, err := controlledLabwcView(window)
		return err == nil && obs.matchesView(window.ref(), pid, view) && time.Now().Before(obs.expires)
	}
	if !check() {
		failed.StructuredContent = map[string]string{"reason": "parent_unverified"}
		return failed
	}
	var token labwcObservationToken
	var tokenOut *labwcObservationToken
	if forClick {
		tokenOut = &token
	}
	img, err := requestLabwcPopup(s.labwc.capture, obs.instance, obs.view, obs.content, obs.token, tokenOut)
	if err != nil {
		failed.StructuredContent = map[string]string{"reason": "popup_capture_rejected"}
		if !errors.Is(err, errLabwcPixelsUnavailable) {
			s.labwc.capture.Close()
		}
		return failed
	}
	if !check() {
		failed.StructuredContent = map[string]string{"reason": "parent_changed"}
		return failed
	}
	var encoded bytes.Buffer
	if png.Encode(&encoded, img) != nil {
		return failed
	}
	result := textResult("Read-only owned popup image. No input credential issued.", false)
	if forClick {
		var nonce [16]byte
		// The earlier parent lifetime is a conservative upper bound.
		if _, err := rand.Read(nonce[:]); err != nil || !time.Now().Before(obs.expires) {
			return failed
		}
		id := hex.EncodeToString(nonce[:])
		s.labwc.popup = &labwcPopupObservation{id: id, parent: *obs, token: token,
			width: img.Bounds().Dx(), height: img.Bounds().Dy()}
		result = textResult("Bound popup image. One click only; no input sent.", false)
		result.StructuredContent = map[string]string{"popup_observation_id": id}
	}
	result.Content = append(result.Content, contentItem{Type: "image", MimeType: "image/png", Data: base64.StdEncoding.EncodeToString(encoded.Bytes())})
	return result
}

func (s *service) clickWindowPopup(args map[string]any) toolCallResult {
	failed := textResult("No valid popup click observation. No input sent.", true)
	if s.labwc == nil || s.labwc.click == nil || actionReadBackEnabled() {
		return failed
	}
	obs := s.labwc.popup
	if obs == nil || optionalString(args, "popup_observation_id") != obs.id ||
		optionalString(args, "app") != strconv.Itoa(obs.parent.owner) {
		return failed
	}
	s.labwc.popup = nil
	x, y := optionalFloat(args, "x"), optionalFloat(args, "y")
	if len(args) != 4 || !popupPoint(x, y, obs.width, obs.height) || !time.Now().Before(obs.parent.expires) {
		return failed
	}
	client, err := atspiForRequest()
	if err != nil {
		return failed
	}
	window := client.node(obs.parent.window.Dest, obs.parent.window.Path)
	pid, parent, err := controlledLabwcView(window)
	if err != nil || !obs.parent.matchesView(window.ref(), pid, parent) || !time.Now().Before(obs.parent.expires) {
		return failed
	}
	if err := checkLabwcChannelIdentity(s.labwc.click, pid); err != nil || !time.Now().Before(obs.parent.expires) {
		return failed
	}
	if err := exchangeLabwcPointer(s.labwc.click, labwcPopupClickPacket(obs.token, int(*x), int(*y)), "popup click", "point"); err != nil {
		return textResult(err.Error(), true)
	}
	return textResult("Targeted popup click queued; application effect unverified.", false)
}

func popupPoint(x, y *float64, width, height int) bool {
	return x != nil && y != nil && *x >= 0 && *x < float64(width) && *y >= 0 && *y < float64(height) &&
		math.Trunc(*x) == *x && math.Trunc(*y) == *y
}

func labwcPopupClickPacket(token labwcObservationToken, x, y int) []byte {
	var packet [28]byte
	copy(packet[:4], "LBPC")
	copy(packet[4:20], token[:])
	binary.LittleEndian.PutUint32(packet[20:24], uint32(x))
	binary.LittleEndian.PutUint32(packet[24:28], uint32(y))
	return packet[:]
}
