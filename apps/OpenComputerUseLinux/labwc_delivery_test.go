package main

import (
	"encoding/json"
	"errors"
	"reflect"
	"testing"
)

func TestLabwcConfirmedStaleDelivery(t *testing.T) {
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	for _, tc := range []struct {
		name     string
		failure  error
		observed bool
		want     bool
	}{
		{"confirmed stale", refusal(codeStale, "changed"), true, true},
		{"unknown", errors.New("Observation changed; no input sent."), true, false},
		{"uncertain", uncertain("Observation changed; no input sent."), true, false},
		{"focus", refusal(codeStateUnavailable, "focus changed"), true, false},
		{"stale after send", &toolError{code: codeStale, delivery: deliveryUncertain}, true, false},
		{"not observed", refusal(codeStale, "changed"), false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := newService()
			s.labwc = &labwcToolSession{}
			req := linuxRequest{Tool: "press_key", App: "123"}
			if tc.observed {
				req.observation = &labwcToolObservation{id: "public-id"}
			}
			calls := 0
			s.run = func(r linuxRequest) (*linuxResponse, error) {
				calls++
				return &linuxResponse{Error: tc.failure.Error(), actionErr: tc.failure}, nil
			}
			result := s.actionResult(req.App, req)
			if !result.IsError || calls != 1 {
				t.Fatal("failure was hidden or retried")
			}
			data, err := json.Marshal(result)
			if err != nil {
				t.Fatal(err)
			}
			var wire struct {
				Fields map[string]string `json:"structuredContent"`
			}
			if err := json.Unmarshal(data, &wire); err != nil {
				t.Fatal(err)
			}
			var want map[string]string
			if tc.want {
				want = map[string]string{"code": "STALE", "delivery": "not_delivered", "tool": "press_key", "app": "123", "observation_id": "public-id"}
				if result.Content[0].Text != "Observation changed; no input sent." {
					t.Fatal("unexpected refusal text")
				}
			}
			if !reflect.DeepEqual(wire.Fields, want) {
				t.Fatalf("wrong delivery metadata: %v", wire.Fields)
			}
		})
	}
}
