package main

import (
	"bytes"
	"strings"
	"testing"
)

func TestRun(t *testing.T) {
	tests := []struct {
		name       string
		args       []string
		wantCode   int
		wantStdout string // substring; empty means "don't check"
		wantStderr string
	}{
		{"no args", nil, exitUsage, "", "usage:"},
		{"unknown command", []string{"deploy"}, exitUsage, "", `unknown command "deploy"`},
		{"version", []string{"version"}, exitOK, "ranlab ", ""},
		{"validate without files", []string{"validate"}, exitUsage, "", "no files given"},
		{"validate good lab", []string{"validate", "../../examples/labs/two-node-vlan.json"},
			exitOK, `lab "two-node-vlan": 3 nodes, 3 links`, ""},
		{"validate bad lab", []string{"validate", "../../schema/testdata/lab/invalid/vlan-4095.json"},
			exitInvalid, "", "/links/0/vlan"},
		{"validate missing file", []string{"validate", "nope.json"},
			exitInvalid, "", "no such file"},
		{"one bad file fails the run", []string{"validate",
			"../../examples/labs/two-node-vlan.json", "../../schema/testdata/lab/invalid/vlan-4095.json"},
			exitInvalid, "ok ", "FAIL"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer // in-memory streams, like io.StringIO in Python
			code := run(tt.args, &stdout, &stderr)
			if code != tt.wantCode {
				t.Errorf("exit code = %d, want %d\nstdout: %s\nstderr: %s", code, tt.wantCode, &stdout, &stderr)
			}
			if !strings.Contains(stdout.String(), tt.wantStdout) {
				t.Errorf("stdout %q does not contain %q", &stdout, tt.wantStdout)
			}
			if !strings.Contains(stderr.String(), tt.wantStderr) {
				t.Errorf("stderr %q does not contain %q", &stderr, tt.wantStderr)
			}
		})
	}
}
