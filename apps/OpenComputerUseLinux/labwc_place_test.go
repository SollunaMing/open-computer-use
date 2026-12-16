package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"os"
	"testing"
	"time"
)

func placeArgs(f *scrollFixture) map[string]any {
	return map[string]any{"app": scrollTestApp, "observation_id": f.obs.id, "x": -30, "y": 140, "width": 520, "height": 370}
}

func TestObservedPlacement(t *testing.T) {
	for _, status := range []byte{0, 1, 2, 3, 4, 5} {
		f := newScrollFixture(t)
		done := scrollPeerExchange(t, f.peer, uint32(os.Getpid()), []byte{status}, func(p []byte) error {
			if string(p[:4]) != "LBM1" || !bytes.Equal(p[4:20], f.token[:]) {
				return fmt.Errorf("bad binding")
			}
			for i, v := range []int32{-30, 140, 520, 370} {
				if int32(binary.LittleEndian.Uint32(p[20+4*i:])) != v {
					return fmt.Errorf("bad geometry")
				}
			}
			return nil
		}, false)
		args := placeArgs(f)
		result := f.service.callTool("place_window", args)
		if result.IsError != (status != 0) || (result.StructuredContent != nil) != (status == 2) {
			t.Fatalf("status %d: %+v", status, result)
		}
		if !f.service.callTool("place_window", args).IsError {
			t.Fatal("replayed")
		}
		_ = f.conn.Close()
		if err := <-done; err != nil {
			t.Fatal(err)
		}
	}
}

func TestObservedPlacementInvalid(t *testing.T) {
	for field, value := range map[string]any{"x": -32769, "y": 1.5, "width": 0, "height": 8193, "view_id": true, "app": "wrong", "observation_id": "other"} {
		f := newScrollFixture(t)
		args := placeArgs(f)
		args[field] = value
		if !f.service.callTool("place_window", args).IsError {
			t.Fatal(field)
		}
		requireNoChannelInput(t, f.conn, f.peer)
	}
	f := newScrollFixture(t)
	f.obs.expires = time.Now().Add(-time.Second)
	if !f.service.callTool("place_window", placeArgs(f)).IsError {
		t.Fatal("expired")
	}
	requireNoChannelInput(t, f.conn, f.peer)
}
