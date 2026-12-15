package main

import (
	"encoding/binary"
	"net"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestLabwcCaptureRejectsInvalidReplies(t *testing.T) {
	box := labwcBox{Width: 2, Height: 2}
	file, err := os.CreateTemp(t.TempDir(), "unsealed")
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	if err := file.Truncate(16); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name                  string
		status, width, height uint32
		fds                   []int
		want                  string
	}{
		{"unavailable", 1, 0, 0, nil, "pixels unavailable"},
		{"unavailable with fd", 1, 0, 0, []int{int(file.Fd())}, "does not match"},
		{"wrong size", 0, 3, 2, []int{int(file.Fd())}, "does not match"},
		{"missing fd", 0, 2, 2, nil, "does not match"},
		{"extra fd", 0, 2, 2, []int{int(file.Fd()), int(file.Fd())}, "does not match"},
		{"truncated rights", 0, 2, 2, []int{int(file.Fd()), int(file.Fd()), int(file.Fd())}, "invalid labwc capture reply"},
		{"unsealed", 0, 2, 2, []int{int(file.Fd())}, "not sealed"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
			if err != nil {
				t.Fatal(err)
			}
			conn, err := openLabwcPrivateChannel(fds[0])
			if err != nil {
				syscall.Close(fds[1])
				t.Fatal(err)
			}
			defer conn.Close()
			peer, err := openLabwcPrivateChannel(fds[1])
			if err != nil {
				t.Fatal(err)
			}
			defer peer.Close()
			if err := conn.SetReadDeadline(time.Now().Add(connectTimeout)); err != nil {
				t.Fatal(err)
			}
			var reply [16]byte
			copy(reply[:], "LBR1")
			for i, value := range [...]uint32{tc.status, tc.width, tc.height} {
				binary.LittleEndian.PutUint32(reply[4+4*i:], value)
			}
			var rights []byte
			if len(tc.fds) > 0 {
				rights = syscall.UnixRights(tc.fds...)
			}
			if _, _, err := peer.WriteMsgUnix(reply[:], rights, nil); err != nil {
				t.Fatal(err)
			}
			img, err := readLabwcCaptureReply(conn, box)
			if img != nil || err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("capture returned image=%t error=%v; want %q", img != nil, err, tc.want)
			}
		})
	}
}

func TestLabwcPopupClickConsumesOnlyMatchingIDAndRefusesOutsideImage(t *testing.T) {
	t.Setenv("OPEN_COMPUTER_USE_ACTION_READ_BACK", "0")
	s := newService()
	obs := &labwcPopupObservation{id: "popup-id", width: 50, height: 20,
		parent: labwcToolObservation{owner: 42, expires: time.Now().Add(time.Second)}}
	s.labwc = &labwcToolSession{click: new(net.UnixConn), popup: obs}
	args := map[string]any{"app": "42", "popup_observation_id": "parent-id", "x": 50, "y": 19}
	if result := s.clickWindowPopup(args); !result.IsError || s.labwc.popup != obs {
		t.Fatal("an ordinary window ID authorized or consumed the popup observation")
	}
	args["popup_observation_id"] = "popup-id"
	if result := s.clickWindowPopup(args); !result.IsError || s.labwc.popup != nil {
		t.Fatal("out-of-bounds click must fail and consume the matching observation")
	}
}

func TestLabwcPopupClickPacketHasSeparateOpcode(t *testing.T) {
	token := labwcObservationToken{0xaa, 0x55}
	packet := labwcPopupClickPacket(token, 22, 19)
	if len(packet) != 28 || string(packet[:4]) != "LBPC" || string(packet[4:20]) != string(token[:]) ||
		binary.LittleEndian.Uint32(packet[20:24]) != 22 || binary.LittleEndian.Uint32(packet[24:28]) != 19 {
		t.Fatalf("unexpected popup click packet: %x", packet)
	}
}

func TestLabwcPopupReplyDoesNotAcceptRootReplyOrToken(t *testing.T) {
	for _, tc := range []struct {
		name, tag string
		size      int
		width     uint32
		want      string
	}{
		{"ordinary refusal", "LBRP", 16, 0, "pixels unavailable"},
		{"root refusal", "LBR1", 16, 0, "invalid labwc capture reply"},
		{"unexpected token", "LBRP", 32, 0, "invalid labwc capture reply"},
		{"oversized popup", "LBRP", 16, 1 << 30, "dimensions exceed"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
			if err != nil {
				t.Fatal(err)
			}
			defer syscall.Close(fds[1])
			conn, err := openLabwcPrivateChannel(fds[0])
			if err != nil {
				t.Fatal(err)
			}
			defer conn.Close()
			if err := conn.SetReadDeadline(time.Now().Add(connectTimeout)); err != nil {
				t.Fatal(err)
			}
			reply := make([]byte, tc.size)
			copy(reply, tc.tag)
			if tc.width == 0 {
				binary.LittleEndian.PutUint32(reply[4:], 1)
			} else {
				binary.LittleEndian.PutUint32(reply[8:], tc.width)
				binary.LittleEndian.PutUint32(reply[12:], 3)
			}
			if _, err := syscall.Write(fds[1], reply); err != nil {
				t.Fatal(err)
			}
			img, err := readLabwcPixelsReply(conn, labwcBox{Width: 10, Height: 10}, nil, true)
			if img != nil || err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("popup returned image=%t error=%v; want %q", img != nil, err, tc.want)
			}
		})
	}
}
