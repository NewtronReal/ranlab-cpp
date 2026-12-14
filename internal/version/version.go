// Package version holds build metadata. The Makefile sets these values at link
// time with -ldflags "-X ...", so they are never edited by hand.
package version

var (
	// Version is the release tag (for example v0.1.0) or "dev" for local builds.
	Version = "dev"
	// Commit is the short git commit the binary was built from.
	Commit = "none"
)

// String returns a one-line description such as "v0.1.0 (a1b2c3d)".
func String() string {
	return Version + " (" + Commit + ")"
}
