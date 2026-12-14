// Command ranlab is the ranlab CLI. For now it only reports its version;
// subcommands (validate, up, down, pkg) arrive in later phases.
package main

import (
	"fmt"
	"os"

	"github.com/NewtronReal/ranlab/internal/version"
)

func main() {
	if len(os.Args) > 1 && (os.Args[1] == "version" || os.Args[1] == "--version") {
		fmt.Println("ranlab", version.String())
		return
	}
	fmt.Fprintln(os.Stderr, "usage: ranlab version")
	os.Exit(2)
}
