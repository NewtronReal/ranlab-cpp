// Command ranlab is the ranlab CLI.
//
//	ranlab version             print the version
//	ranlab validate FILE...    check lab files without deploying them
//
// More subcommands (up, down, pkg) arrive in later phases.
package main

import (
	"errors"
	"fmt"
	"io"
	"os"

	"github.com/NewtronReal/ranlab/internal/lab"
	"github.com/NewtronReal/ranlab/internal/version"
)

// Exit codes, following the common convention.
const (
	exitOK      = 0 // success
	exitInvalid = 1 // ran fine, but the input is wrong (like grep finding nothing)
	exitUsage   = 2 // the command line itself is wrong
)

const usage = `usage:
  ranlab version
  ranlab validate FILE...
`

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

// run is main without the side effects: it takes the arguments and the output
// streams and returns an exit code, so tests can call it directly.
func run(args []string, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		fmt.Fprint(stderr, usage)
		return exitUsage
	}
	switch args[0] {
	case "version", "--version":
		fmt.Fprintln(stdout, "ranlab", version.String())
		return exitOK
	case "validate":
		return validate(args[1:], stdout, stderr)
	case "help", "-h", "--help":
		fmt.Fprint(stdout, usage)
		return exitOK
	default:
		fmt.Fprintf(stderr, "ranlab: unknown command %q\n%s", args[0], usage)
		return exitUsage
	}
}

// validate checks each file and reports every problem in every file.
func validate(files []string, stdout, stderr io.Writer) int {
	if len(files) == 0 {
		fmt.Fprint(stderr, "ranlab validate: no files given\n"+usage)
		return exitUsage
	}
	code := exitOK
	for _, f := range files {
		l, err := lab.Load(f)
		if err == nil {
			fmt.Fprintf(stdout, "ok    %s (lab %q: %d nodes, %d links)\n", f, l.Name, len(l.Nodes), len(l.Links))
			continue
		}
		code = exitInvalid
		var verr *lab.ValidationError
		if errors.As(err, &verr) {
			fmt.Fprintf(stderr, "FAIL  %s: %d problem(s)\n", f, len(verr.Problems))
			for _, p := range verr.Problems {
				fmt.Fprintf(stderr, "      %s\n", p)
			}
		} else {
			fmt.Fprintf(stderr, "FAIL  %s: %v\n", f, err)
		}
	}
	return code
}
