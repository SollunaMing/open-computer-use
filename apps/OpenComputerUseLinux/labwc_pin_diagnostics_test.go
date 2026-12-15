package main

import "testing"

func TestPinnedCaptureRefusalCategoriesAreRedacted(t *testing.T) {
	for _, test := range []struct {
		upstream string
		want     string
	}{
		{"pinned app could not be resolved on accessibility bus", "app_resolution_failed"},
		{"no unique visible native labwc window matches the selected window", "target_unverified"},
		{errLabwcPixelsUnavailable.Error(), "pixels_unavailable"},
		{"labwc capture dimensions exceed the pixel limit", "geometry_unavailable"},
		{"invalid labwc capture reply", "capture_channel_rejected"},
		{"secret browser title or path", "verification_failed"},
	} {
		result := pinnedCaptureRefusal(textResult(test.upstream, true))
		if !result.IsError || result.StructuredContent["code"] != "PINNED_CAPTURE_UNAVAILABLE" ||
			result.StructuredContent["reason"] != test.want || len(result.Content) != 1 ||
			result.Content[0].Text != "The pinned window could not be verified. No image returned." {
			t.Fatalf("unsafe or incorrect diagnostic: %+v", result)
		}
	}
}

func TestPinnedCapturePostconditionIsNotAnUpstreamFailure(t *testing.T) {
	result := pinnedCaptureRefusal(toolCallResult{})
	if !result.IsError || result.StructuredContent["reason"] != "capture_postcondition_failed" {
		t.Fatalf("unexpected postcondition diagnostic: %+v", result)
	}
}
