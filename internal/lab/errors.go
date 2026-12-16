package lab

import (
	"fmt"
	"strings"
)

// Problem is one thing wrong with a lab file.
type Problem struct {
	// Path is a JSON Pointer to the offending value, e.g. "/links/2/node".
	// The schema library reports paths the same way, so all problems look alike.
	Path    string
	Message string
}

func (p Problem) String() string {
	if p.Path == "" {
		return "(top level): " + p.Message
	}
	return p.Path + ": " + p.Message
}

// ValidationError is returned when a lab file is readable but wrong.
// It carries every problem found, not just the first, so a user can fix them
// all in one go. Callers detect it with errors.As.
type ValidationError struct {
	File     string // may be empty when the lab did not come from a file
	Problems []Problem
}

// Error makes *ValidationError satisfy Go's built-in error interface.
func (e *ValidationError) Error() string {
	var b strings.Builder
	name := e.File
	if name == "" {
		name = "lab"
	}
	fmt.Fprintf(&b, "%s: %d problem(s)", name, len(e.Problems))
	for _, p := range e.Problems {
		b.WriteString("\n  ")
		b.WriteString(p.String())
	}
	return b.String()
}

// problems collects Problems while a check runs.
type problems []Problem

func (ps *problems) add(path, format string, args ...any) {
	*ps = append(*ps, Problem{Path: path, Message: fmt.Sprintf(format, args...)})
}
