package main

import (
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode"
)

func labwcExportTargetTool() toolDefinition {
	return toolDefinition{
		Name:        "inspect_export_target",
		Description: "Compare the unique file-name field in the pinned Save As dialog with an absolute HTML target. Returns only fixed classifications, never field contents or an input credential.",
		Annotations: defaultAnnotations(),
		InputSchema: objectSchema(map[string]any{
			"app":             stringProperty("Decimal application PID from the observation."),
			"observation_id":  stringProperty("Current observation ID of the pinned Save As dialog."),
			"target":          stringProperty("Expected absolute path to the new HTML file."),
			"file_name_label": stringProperty("Optional observed File name label box: x,y,width,height,image_width,image_height."),
		}, []string{"app", "observation_id", "target"}),
	}
}

type exportNameAnchor struct {
	label         frame
	width, height float64
}

var exportAnchorPattern = regexp.MustCompile(`^[0-9]{1,4}(,[0-9]{1,4}){5}$`)

func parseExportNameAnchor(raw string) *exportNameAnchor {
	if !exportAnchorPattern.MatchString(raw) {
		return nil
	}
	var n [6]float64
	for i, token := range strings.Split(raw, ",") {
		v, _ := strconv.Atoi(token)
		n[i] = float64(v)
	}
	if n[2] < 12 || n[2] > 180 || n[3] < 5 || n[3] > 40 || n[4] > 8192 || n[5] > 8192 ||
		n[0]+n[2] > n[4] || n[1]+n[3] > n[5] {
		return nil
	}
	return &exportNameAnchor{frame{X: n[0], Y: n[1], Width: n[2], Height: n[3]}, n[4], n[5]}
}

func (a *exportNameAnchor) matches(dialog, entry *frame) bool {
	if exportFormatGeometry(dialog, entry) == "" || a.width != dialog.Width || a.height != dialog.Height {
		return false
	}
	right := a.label.X + a.label.Width
	centerY := a.label.Y + a.label.Height/2
	return entry.X >= right && entry.X-right <= 140 && entry.Width >= 96 && entry.Height <= 64 &&
		centerY >= entry.Y+2 && centerY < entry.Y+entry.Height-2
}

func validExportTarget(target string) bool {
	return len(target) <= 512 && filepath.IsAbs(target) && filepath.Clean(target) == target &&
		(filepath.Ext(target) == ".html" || filepath.Ext(target) == ".htm") &&
		!strings.ContainsFunc(target, unicode.IsControl)
}

func (s *service) inspectExportTarget(args map[string]any) toolCallResult {
	target := optionalString(args, "target")
	var anchor *exportNameAnchor
	_, hasAnchor := args["file_name_label"]
	if hasAnchor {
		anchor = parseExportNameAnchor(optionalString(args, "file_name_label"))
	}
	if !validExportTarget(target) || (hasAnchor && (len(args) != 4 || anchor == nil)) || (!hasAnchor && len(args) != 3) {
		return textResult("Expected an absolute HTML target. No input sent.", true)
	}
	return s.inspectObservedAX(map[string]any{"app": args["app"], "observation_id": args["observation_id"]},
		func(window *accessible, owner int, deadline time.Time) map[string]string {
			if !strings.EqualFold(strings.TrimSpace(window.Name()), "Save As") {
				return nil
			}
			hints, _ := readExportDialogWithAnchor(window, owner, deadline, nil, target, anchor)
			return hints
		})
}
