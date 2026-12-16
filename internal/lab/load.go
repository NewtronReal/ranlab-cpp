package lab

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strings"
	"sync"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"github.com/santhosh-tekuri/jsonschema/v6/kind"
	"golang.org/x/text/language"
	"golang.org/x/text/message"

	"github.com/NewtronReal/ranlab/schema"
)

// MaxFileSize caps how much of a lab file we read. Lab files are small; a huge
// one is a mistake or an attack, and should not be loaded into memory.
const MaxFileSize = 1 << 20 // 1 MiB

const labSchemaID = "https://schemas.ranlab.invalid/0.1/lab.schema.json"

// printer formats the schema library's error messages in English.
var printer = message.NewPrinter(language.English)

// labSchema compiles the embedded schemas the first time it is called and
// returns the same result ever after. sync.OnceValues is Go's version of
// Python's functools.cache on a function with no arguments.
var labSchema = sync.OnceValues(func() (*jsonschema.Schema, error) {
	c := jsonschema.NewCompiler()
	files, err := fs.Glob(schema.FS, "*.schema.json")
	if err != nil {
		return nil, err
	}
	for _, name := range files {
		data, err := schema.FS.ReadFile(name)
		if err != nil {
			return nil, err
		}
		doc, err := jsonschema.UnmarshalJSON(bytes.NewReader(data))
		if err != nil {
			return nil, fmt.Errorf("embedded schema %s: %w", name, err)
		}
		id, _ := doc.(map[string]any)["$id"].(string)
		if id == "" {
			return nil, fmt.Errorf("embedded schema %s has no $id", name)
		}
		// Register each schema under its $id, so "$ref": "common.schema.json#..."
		// resolves locally. Nothing is ever fetched from the network.
		if err := c.AddResource(id, doc); err != nil {
			return nil, fmt.Errorf("embedded schema %s: %w", name, err)
		}
	}
	return c.Compile(labSchemaID)
})

// Load reads, checks and decodes the lab file at path.
//
// It returns a *ValidationError (use errors.As) when the file is valid JSON
// but breaks the schema or the semantic rules, and an ordinary error when the
// file cannot be read or is not JSON at all.
func Load(path string) (*Lab, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err // already says "open <path>: no such file or directory"
	}
	defer f.Close() // runs when Load returns, however it returns (like a C++ destructor)

	data, err := readCapped(f, path)
	if err != nil {
		return nil, err
	}
	lab, err := Parse(data)
	var verr *ValidationError
	if errors.As(err, &verr) {
		verr.File = path
	}
	return lab, err
}

// Parse checks and decodes a lab from JSON bytes. See Load for the errors.
func Parse(data []byte) (*Lab, error) {
	// 1. Structure: check against the JSON Schema.
	doc, err := jsonschema.UnmarshalJSON(bytes.NewReader(data))
	if err != nil {
		return nil, fmt.Errorf("not valid JSON: %w", err)
	}
	sch, err := labSchema()
	if err != nil {
		return nil, fmt.Errorf("loading the lab schema: %w", err) // a bug in ranlab, not in the file
	}
	if err := sch.Validate(doc); err != nil {
		var ve *jsonschema.ValidationError
		if errors.As(err, &ve) {
			return nil, &ValidationError{Problems: schemaProblems(ve)}
		}
		return nil, err
	}

	// 2. Decode into Go structs. The schema already rejected unknown fields, so
	// if DisallowUnknownFields fails here, a field is in the schema but missing
	// from the Go struct: the two have drifted apart, and the tests catch it.
	var lab Lab
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&lab); err != nil {
		return nil, fmt.Errorf("decoding lab (schema and Go types disagree?): %w", err)
	}
	lab.applyDefaults()

	// 3. Meaning: cross-references and duplicates.
	if err := lab.Validate(); err != nil {
		return nil, err
	}
	return &lab, nil
}

// readCapped reads at most MaxFileSize bytes and fails if there is more.
func readCapped(f *os.File, path string) ([]byte, error) {
	var buf bytes.Buffer
	n, err := buf.ReadFrom(io.LimitReader(f, MaxFileSize+1))
	if err != nil {
		return nil, fmt.Errorf("reading %s: %w", path, err)
	}
	if n > MaxFileSize {
		return nil, fmt.Errorf("%s is larger than %d bytes", path, MaxFileSize)
	}
	return buf.Bytes(), nil
}

// schemaProblems flattens the library's tree of errors into a list.
//
// The library returns a tree: the root says "doesn't validate", and its
// Causes say why. We report the leaves (the actual reasons), except under
// oneOf/anyOf, where the leaves are "branch 1 failed because..., branch 2
// failed because..." and the parent's single message is clearer.
func schemaProblems(root *jsonschema.ValidationError) []Problem {
	var out []Problem
	var walk func(e *jsonschema.ValidationError)
	walk = func(e *jsonschema.ValidationError) {
		switch e.ErrorKind.(type) {
		case *kind.OneOf, *kind.AnyOf:
			out = append(out, schemaProblem(e))
			return
		}
		if len(e.Causes) == 0 {
			out = append(out, schemaProblem(e))
			return
		}
		for _, c := range e.Causes {
			walk(c)
		}
	}
	walk(root)
	return out
}

// hints replace the library's generic message for rules where it says only
// which keyword failed ("'oneOf' failed"). The key is the end of the failing
// rule's location inside lab.schema.json.
var hints = map[string]string{
	"/properties/nodes/items/oneOf":    `a node needs exactly one of "package" or "image" ("command" only with "image")`,
	"/properties/links/items/then/not": `an access port takes "vlan", not "vlans"`,
	"/properties/links/items/else/not": `a trunk port takes "vlans", not "vlan"`,
}

func schemaProblem(e *jsonschema.ValidationError) Problem {
	path := ""
	if len(e.InstanceLocation) > 0 {
		path = "/" + strings.Join(e.InstanceLocation, "/")
	}
	msg := e.ErrorKind.LocalizedString(printer)
	// SchemaURL locates the schema object holding the rule (".../links/items/then");
	// KeywordPath names the rule inside it ("not"). Together: ".../then/not".
	keyword := e.ErrorKind.KeywordPath()
	if _, ok := e.ErrorKind.(*kind.Not); ok && len(keyword) == 0 {
		keyword = []string{"not"} // the library's Not kind reports an empty path
	}
	rule := e.SchemaURL + "/" + strings.Join(keyword, "/")
	for suffix, hint := range hints {
		if strings.HasSuffix(rule, suffix) {
			msg = hint
			break
		}
	}
	return Problem{Path: path, Message: msg}
}
