// Package lab loads and validates lab files (lab.json).
//
// The types here mirror schema/lab.schema.json. The schema checks structure;
// Validate checks meaning (cross-references and duplicates).
package lab

// Lab is the desired state of one lab, as written in lab.json.
type Lab struct {
	SchemaVersion string       `json:"schemaVersion"`
	Name          string       `json:"name"`
	Description   string       `json:"description,omitempty"`
	Switches      []Switch     `json:"switches"`
	Nodes         []Node       `json:"nodes"`
	Links         []Link       `json:"links,omitempty"`
	Impairments   []Impairment `json:"impairments,omitempty"`
	Streams       []Stream     `json:"streams,omitempty"`
}

// Switch is one software switch. Only the linux-bridge driver exists in v1.
type Switch struct {
	Name   string `json:"name"`
	Driver string `json:"driver,omitempty"`
}

// Node is one container. Exactly one of Package or Image is set.
type Node struct {
	Name    string            `json:"name"`
	Package string            `json:"package,omitempty"` // "name@version"
	Image   string            `json:"image,omitempty"`
	Command []string          `json:"command,omitempty"`
	Env     map[string]string `json:"env,omitempty"`
	Logging *Logging          `json:"logging,omitempty"` // nil means "use the package default"
}

// Logging overrides a node's log level.
type Logging struct {
	Level string `json:"level"`
}

// Port modes.
const (
	ModeAccess = "access"
	ModeTrunk  = "trunk"
)

// Link plugs one node interface into a switch port.
type Link struct {
	Node   string `json:"node"`
	Iface  string `json:"iface"`
	Switch string `json:"switch"`
	Mode   string `json:"mode"`
	VLAN   int    `json:"vlan,omitempty"`  // access ports
	VLANs  []int  `json:"vlans,omitempty"` // trunk ports
	MTU    int    `json:"mtu,omitempty"`
	State  string `json:"state,omitempty"`
}

// ID is how the API names a link: "<node>:<iface>".
func (l Link) ID() string {
	return l.Node + ":" + l.Iface
}

// Impairment is a tc netem setting on the host side of a node port.
type Impairment struct {
	Node     string  `json:"node"`
	Iface    string  `json:"iface"`
	DelayUs  int     `json:"delayUs,omitempty"`
	JitterUs int     `json:"jitterUs,omitempty"`
	LossPct  float64 `json:"lossPct,omitempty"`
	RateMbit float64 `json:"rateMbit,omitempty"`
}

// Stream routes events from some nodes to another node (docs/design/streams.md).
type Stream struct {
	Name          string        `json:"name"`
	From          StreamFrom    `json:"from"`
	Filter        *StreamFilter `json:"filter,omitempty"`
	To            StreamTo      `json:"to"`
	MaxRatePerSec int           `json:"maxRatePerSec,omitempty"`
}

// StreamFrom selects the source nodes and topics of a stream.
type StreamFrom struct {
	Nodes  []string `json:"nodes"`
	Topics []string `json:"topics"`
}

// StreamFilter narrows what a stream delivers.
type StreamFilter struct {
	MinLevel string `json:"minLevel,omitempty"`
}

// StreamTo is the receiving node of a stream.
type StreamTo struct {
	Node string `json:"node"`
}

// Defaults the schema documents with "default": filled in by applyDefaults
// so the rest of ranlab never has to check for empty values.
const (
	DefaultDriver        = "linux-bridge"
	DefaultMTU           = 1500
	DefaultLinkState     = "up"
	DefaultMaxRatePerSec = 200
)

// applyDefaults fills in optional fields that were left out.
func (l *Lab) applyDefaults() {
	for i := range l.Switches {
		if l.Switches[i].Driver == "" {
			l.Switches[i].Driver = DefaultDriver
		}
	}
	for i := range l.Links {
		if l.Links[i].MTU == 0 {
			l.Links[i].MTU = DefaultMTU
		}
		if l.Links[i].State == "" {
			l.Links[i].State = DefaultLinkState
		}
	}
	for i := range l.Streams {
		if l.Streams[i].MaxRatePerSec == 0 {
			l.Streams[i].MaxRatePerSec = DefaultMaxRatePerSec
		}
	}
}
