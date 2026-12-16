package lab

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Every example lab in the repo must load. This also catches drift between
// the schema and the Go structs (DisallowUnknownFields in Parse).
func TestExamplesLoad(t *testing.T) {
	files, err := filepath.Glob("../../examples/labs/*.json")
	if err != nil || len(files) == 0 {
		t.Fatalf("no example labs found (err=%v)", err)
	}
	for _, f := range files {
		t.Run(filepath.Base(f), func(t *testing.T) {
			if _, err := Load(f); err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestTwoNodeVLANContents(t *testing.T) {
	lab, err := Load("../../examples/labs/two-node-vlan.json")
	if err != nil {
		t.Fatal(err)
	}
	if lab.Name != "two-node-vlan" || len(lab.Nodes) != 3 || len(lab.Links) != 3 {
		t.Fatalf("unexpected lab: name=%q nodes=%d links=%d", lab.Name, len(lab.Nodes), len(lab.Links))
	}
	// Defaults were filled in.
	if got := lab.Switches[0].Driver; got != DefaultDriver {
		t.Errorf("switch driver = %q, want %q", got, DefaultDriver)
	}
	if got := lab.Links[0].MTU; got != DefaultMTU {
		t.Errorf("link MTU = %d, want %d", got, DefaultMTU)
	}
	if got := lab.Links[2].VLAN; got != 200 {
		t.Errorf("node c VLAN = %d, want 200", got)
	}
	if got := lab.Links[0].ID(); got != "a:eth1" {
		t.Errorf("link ID = %q, want a:eth1", got)
	}
}

// The schema fixtures shared with scripts/validate-schemas.py: Go must reach
// the same verdict as Python on every one.
func TestSchemaFixtures(t *testing.T) {
	for _, want := range []string{"valid", "invalid"} {
		files, _ := filepath.Glob("../../schema/testdata/lab/" + want + "/*.json")
		if len(files) == 0 {
			t.Fatalf("no %s fixtures found", want)
		}
		for _, f := range files {
			t.Run(want+"/"+filepath.Base(f), func(t *testing.T) {
				_, err := Load(f)
				switch {
				case want == "valid" && err != nil:
					t.Fatalf("should load, got: %v", err)
				case want == "invalid" && err == nil:
					t.Fatal("should be rejected, but it loaded")
				case want == "invalid":
					var verr *ValidationError
					if !errors.As(err, &verr) {
						t.Fatalf("want a *ValidationError, got %T: %v", err, err)
					}
				}
			})
		}
	}
}

// base is a valid lab; each semantic case below breaks it in one way.
const base = `{
  "schemaVersion": "0.1", "name": "t",
  "switches": [{ "name": "sw0" }],
  "nodes": [{ "name": "a", "image": "alpine" }, { "name": "b", "image": "alpine" }],
  "links": [
    { "node": "a", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 100 },
    { "node": "b", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 100 }
  ]
}`

func TestSemanticChecks(t *testing.T) {
	tests := []struct {
		name     string
		json     string
		wantPath string
		wantMsg  string
	}{
		{
			name:     "duplicate node",
			json:     strings.Replace(base, `"name": "b"`, `"name": "a"`, 1),
			wantPath: "/nodes/1/name",
			wantMsg:  `duplicate name "a"`,
		},
		{
			name:     "link to unknown node",
			json:     strings.Replace(base, `"node": "b"`, `"node": "zz"`, 1),
			wantPath: "/links/1/node",
			wantMsg:  `unknown node "zz"`,
		},
		{
			name:     "link to unknown switch",
			json:     strings.Replace(base, `"switch": "sw0", "mode": "access", "vlan": 100 },`, `"switch": "sw9", "mode": "access", "vlan": 100 },`, 1),
			wantPath: "/links/0/switch",
			wantMsg:  `unknown switch "sw9"`,
		},
		{
			name:     "same port wired twice",
			json:     strings.Replace(base, `"node": "b"`, `"node": "a"`, 1),
			wantPath: "/links/1/iface",
			wantMsg:  "port a:eth1 is already wired by /links/0",
		},
		{
			name:     "impairment on unwired port",
			json:     fmtBase(`"impairments": [{ "node": "a", "iface": "fh0", "delayUs": 5 }]`),
			wantPath: "/impairments/0",
			wantMsg:  "no link for port a:fh0",
		},
		{
			name:     "stream from unknown node",
			json:     fmtBase(`"streams": [{ "name": "s", "from": { "nodes": ["x"], "topics": ["node.log"] }, "to": { "node": "a" } }]`),
			wantPath: "/streams/0/from/nodes/0",
			wantMsg:  `unknown node "x"`,
		},
		{
			name:     "stream to itself",
			json:     fmtBase(`"streams": [{ "name": "s", "from": { "nodes": ["a"], "topics": ["node.log"] }, "to": { "node": "a" } }]`),
			wantPath: "/streams/0/from/nodes/0",
			wantMsg:  "cannot stream to itself",
		},
		{
			name:     "hint: access port with vlans",
			json:     strings.Replace(base, `"vlan": 100 },`, `"vlan": 100, "vlans": [100] },`, 1),
			wantPath: "/links/0",
			wantMsg:  `an access port takes "vlan", not "vlans"`,
		},
		{
			name:     "hint: node with package and image",
			json:     strings.Replace(base, `"image": "alpine" },`, `"image": "alpine", "package": "p@1.0.0" },`, 1),
			wantPath: "/nodes/0",
			wantMsg:  `exactly one of "package" or "image"`,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := Parse([]byte(tt.json))
			var verr *ValidationError
			if !errors.As(err, &verr) {
				t.Fatalf("want a *ValidationError, got %v", err)
			}
			for _, p := range verr.Problems {
				if p.Path == tt.wantPath && strings.Contains(p.Message, tt.wantMsg) {
					return // found the expected problem
				}
			}
			t.Fatalf("no problem at %s containing %q; got:\n%v", tt.wantPath, tt.wantMsg, verr)
		})
	}
}

// All problems are reported together, not just the first.
func TestReportsEveryProblem(t *testing.T) {
	bad := strings.Replace(base, `"node": "a"`, `"node": "x"`, 1)
	bad = strings.Replace(bad, `"node": "b"`, `"node": "y"`, 1)
	_, err := Parse([]byte(bad))
	var verr *ValidationError
	if !errors.As(err, &verr) || len(verr.Problems) != 2 {
		t.Fatalf("want 2 problems, got %v", err)
	}
}

func TestNotJSON(t *testing.T) {
	_, err := Parse([]byte(`{ "schemaVersion": `))
	var verr *ValidationError
	if err == nil || errors.As(err, &verr) {
		t.Fatalf("want a plain (non-validation) error, got %v", err)
	}
}

func TestMissingFile(t *testing.T) {
	_, err := Load("does-not-exist.json")
	if !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("want os.ErrNotExist, got %v", err)
	}
}

func TestFileTooLarge(t *testing.T) {
	path := filepath.Join(t.TempDir(), "big.json") // t.TempDir is deleted after the test
	if err := os.WriteFile(path, make([]byte, MaxFileSize+1), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(path); err == nil || !strings.Contains(err.Error(), "larger than") {
		t.Fatalf("want a size error, got %v", err)
	}
}

// fmtBase adds one top-level field to base, just before its closing brace.
func fmtBase(field string) string {
	return strings.Replace(base, "]\n}", "],\n  "+field+"\n}", 1)
}
