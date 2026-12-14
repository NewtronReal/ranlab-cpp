package version

import "testing"

func TestString(t *testing.T) {
	Version, Commit = "v1.2.3", "abc1234"
	if got, want := String(), "v1.2.3 (abc1234)"; got != want {
		t.Fatalf("String() = %q, want %q", got, want)
	}
}
