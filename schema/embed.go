// Package schema embeds ranlab's JSON Schemas into every binary that imports
// it, so validation works without the repository on disk.
package schema

import "embed"

// FS holds every *.schema.json file in this directory, read at build time.
//
//go:embed *.schema.json
var FS embed.FS
