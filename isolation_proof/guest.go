//go:build linux && arm64

// Fixed synthetic worker. This program is only intended as initramfs PID 1.
package main

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

const fixture = "PatchTrial synthetic guest fixture v1\n"

func parameters() (map[string]string, error) {
	data, err := os.ReadFile("/proc/cmdline")
	if err != nil {
		return nil, err
	}
	params := map[string]string{}
	for _, part := range strings.Fields(string(data)) {
		key, value, ok := strings.Cut(part, "=")
		if !ok || !strings.HasPrefix(key, "patchtrial.") {
			continue
		}
		if _, exists := params[key]; exists {
			return nil, errors.New("duplicate synthetic boot parameter")
		}
		params[key] = value
	}
	mode := params["patchtrial.mode"]
	nonce := params["patchtrial.nonce"]
	decoded, err := hex.DecodeString(nonce)
	if len(params) != 3 || (mode != "normal" && mode != "stall") || err != nil || len(decoded) != 16 {
		return nil, errors.New("invalid synthetic boot parameters")
	}
	return params, nil
}

func utsText(data []int8) string {
	var text strings.Builder
	for _, b := range data {
		if b == 0 {
			break
		}
		text.WriteByte(byte(b))
	}
	return text.String()
}

func memTotal() (int, error) {
	data, err := os.ReadFile("/proc/meminfo")
	if err != nil {
		return 0, err
	}
	for _, line := range strings.Split(string(data), "\n") {
		f := strings.Fields(line)
		if len(f) == 3 && f[0] == "MemTotal:" && f[2] == "kB" {
			return strconv.Atoi(f[1])
		}
	}
	return 0, errors.New("no MemTotal observation")
}

func devices() ([]int, error) {
	entries, err := os.ReadDir("/sys/bus/virtio/devices")
	if err != nil {
		return nil, err
	}
	ids := make([]int, 0, len(entries))
	for _, entry := range entries {
		kind, err := os.ReadFile(filepath.Join("/sys/bus/virtio/devices", entry.Name(), "device"))
		if err != nil {
			return nil, err
		}
		id, err := strconv.ParseInt(strings.TrimSpace(string(kind)), 0, 32)
		if err != nil {
			return nil, err
		}
		ids = append(ids, int(id))
	}
	slices.Sort(ids)
	return ids, nil
}

func loopbackOnly() error {
	ifs, err := net.Interfaces()
	if err != nil {
		return err
	}
	if len(ifs) != 1 || ifs[0].Name != "lo" || ifs[0].Flags&net.FlagLoopback == 0 {
		return fmt.Errorf("not a loopback-only guest: %v", ifs)
	}
	return nil
}

func bringUpLoopback() error {
	// Linux arm64 ifreq: IFNAMSIZ bytes followed by the aligned union.
	var req struct {
		name  [16]byte
		flags uint16
		pad   [22]byte
	}
	copy(req.name[:], "lo")
	fd, err := syscall.Socket(syscall.AF_INET, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), syscall.SIOCGIFFLAGS, uintptr(unsafe.Pointer(&req))); errno != 0 {
		return errno
	}
	req.flags |= syscall.IFF_UP
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), syscall.SIOCSIFFLAGS, uintptr(unsafe.Pointer(&req))); errno != 0 {
		return errno
	}
	return nil
}

func checkTCP(family, loopback, outside string) error {
	listener, err := net.Listen(family, loopback)
	if err != nil {
		return fmt.Errorf("local %s listener: %w", family, err)
	}
	defer listener.Close()
	dialer := net.Dialer{Timeout: 400 * time.Millisecond}
	client, err := dialer.Dial(family, listener.Addr().String())
	if err != nil {
		return fmt.Errorf("local %s control: %w", family, err)
	}
	client.Close()
	peer, err := dialer.Dial(family, outside)
	if err == nil {
		peer.Close()
		return fmt.Errorf("unexpected off-guest %s connection", family)
	}
	if !errors.Is(err, syscall.ENETUNREACH) {
		return fmt.Errorf("expected missing %s route, got: %w", family, err)
	}
	return nil
}

func checkWorkspace() (uint64, error) {
	if err := syscall.Mount("tmpfs", "/workspace", "tmpfs", syscall.MS_NOEXEC|syscall.MS_NODEV|syscall.MS_NOSUID,
		"size=1048576,mode=0700"); err != nil {
		return 0, err
	}
	var usage syscall.Statfs_t
	if err := syscall.Statfs("/workspace", &usage); err != nil {
		return 0, err
	}
	capacity := usage.Blocks * uint64(usage.Bsize)
	entries, err := os.ReadDir("/workspace")
	if err != nil || len(entries) != 0 || usage.Type != 0x01021994 || capacity != 1_048_576 {
		return 0, fmt.Errorf("workspace is not the expected empty bounded tmpfs: %v, %d", err, capacity)
	}
	marker := []byte("written by this synthetic guest")
	path := "/workspace/synthetic-output.txt"
	if err := os.WriteFile(path, marker, 0600); err != nil {
		return 0, err
	}
	actual, err := os.ReadFile(path)
	if err != nil || !bytes.Equal(actual, marker) {
		return 0, fmt.Errorf("workspace write/read control failed: %v", err)
	}
	if err := os.WriteFile("/workspace/over-limit", make([]byte, 2*1_048_576), 0600); !errors.Is(err, syscall.ENOSPC) {
		return 0, fmt.Errorf("workspace did not reject the bounded over-limit write: %v", err)
	}
	return capacity, nil
}

func probe() (map[string]any, error) {
	if err := syscall.Mount("proc", "/proc", "proc", syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, ""); err != nil {
		return nil, err
	}
	if err := syscall.Mount("sysfs", "/sys", "sysfs", syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC, ""); err != nil {
		return nil, err
	}
	params, err := parameters()
	if err != nil {
		return nil, err
	}
	var uts syscall.Utsname
	if err := syscall.Uname(&uts); err != nil {
		return nil, err
	}
	system, machine := utsText(uts.Sysname[:]), utsText(uts.Machine[:])
	cpus := runtime.NumCPU()
	online, err := os.ReadFile("/sys/devices/system/cpu/online")
	if err != nil || strings.TrimSpace(string(online)) != "0" || cpus != 1 || system != "Linux" || machine != "aarch64" {
		return nil, fmt.Errorf("unexpected synthetic VM CPU/platform: %v, %d, %q, %s, %s", err, cpus, online, system, machine)
	}
	mem, err := memTotal()
	if err != nil || mem < 393_216 || mem > 524_288 {
		return nil, fmt.Errorf("unexpected guest memory: %d KiB, %v", mem, err)
	}
	ids, err := devices()
	if err != nil || !slices.Equal(ids, []int{3}) {
		return nil, fmt.Errorf("unexpected guest virtio devices: %v, %v", ids, err)
	}
	blocks, err := os.ReadDir("/sys/block")
	if err != nil || len(blocks) != 0 {
		return nil, fmt.Errorf("guest exposes block devices: %v, %v", blocks, err)
	}
	canary, err := hex.DecodeString(params["patchtrial.canary"])
	path := string(canary)
	if err != nil || !filepath.IsAbs(path) || filepath.Clean(path) != path || filepath.Base(path) != "host-only.txt" || !strings.Contains(path, "/patchtrial-worker.") {
		return nil, errors.New("invalid synthetic host canary path")
	}
	if _, err := os.Lstat(path); !errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("synthetic host canary was visible or its check failed: %v", err)
	}
	data, err := os.ReadFile("/fixture.txt")
	if err != nil || string(data) != fixture {
		return nil, fmt.Errorf("guest fixture read control failed: %v", err)
	}
	if err := loopbackOnly(); err != nil {
		return nil, err
	}
	if err := bringUpLoopback(); err != nil {
		return nil, err
	}
	if err := checkTCP("tcp4", "127.0.0.1:0", "192.0.2.1:443"); err != nil {
		return nil, err
	}
	if err := checkTCP("tcp6", "[::1]:0", "[2001:db8::1]:443"); err != nil {
		return nil, err
	}
	capacity, err := checkWorkspace()
	if err != nil {
		return nil, err
	}
	mode, phase := params["patchtrial.mode"], "passed"
	if mode == "stall" {
		phase = "held"
	}
	return map[string]any{
		"system": system, "machine": machine, "mode": mode, "phase": phase, "nonce": params["patchtrial.nonce"],
		"cpus": cpus, "mem_kib": mem, "interfaces": []string{"lo"}, "virtio_ids": ids, "diskless": true,
		"host_canary_absent": true, "guest_fixture_read": true, "local_tcp4": true, "local_tcp6": true,
		"off_guest_tcp4": "ENETUNREACH", "off_guest_tcp6": "ENETUNREACH", "workspace_bytes": capacity,
		"workspace_initially_empty": true, "workspace_write_ok": true, "workspace_limit_enforced": true,
	}, nil
}

func main() {
	if os.Getpid() != 1 {
		fmt.Fprintln(os.Stderr, "This synthetic probe requires Linux guest PID 1")
		os.Exit(2)
	}
	record, err := probe()
	if err == nil {
		var wire []byte
		wire, err = json.Marshal(record)
		if err == nil {
			_, err = fmt.Fprintf(os.Stdout, "PATCHTRIAL_VM_RESULT %s\n", wire)
		}
		if err == nil && record["mode"] == "stall" {
			for {
				time.Sleep(time.Second)
			}
		}
	}
	if err != nil {
		fmt.Fprintf(os.Stdout, "PATCHTRIAL_VM_ERROR %v\n", err)
	}
	// Let the serial device deliver the complete record before poweroff.
	time.Sleep(150 * time.Millisecond)
	if err := syscall.Reboot(syscall.LINUX_REBOOT_CMD_POWER_OFF); err != nil {
		fmt.Fprintf(os.Stdout, "PATCHTRIAL_VM_ERROR guest poweroff: %v\n", err)
	}
	for {
		time.Sleep(time.Second)
	}
}
