package lab

import "fmt"

// Validate checks what the schema cannot: that names are unique and that every
// reference (a link's node and switch, an impairment's port, a stream's nodes)
// points at something that exists. It assumes the lab already passed the schema.
//
// It returns nil, or a *ValidationError listing every problem.
func (l *Lab) Validate() error {
	var ps problems

	// Sets of known names. Go has no set type; a map to struct{} is the idiom
	// (struct{} takes zero bytes). Python: set(). C++: std::unordered_set.
	switches := uniqueNames(&ps, "/switches", len(l.Switches), func(i int) string { return l.Switches[i].Name })
	nodes := uniqueNames(&ps, "/nodes", len(l.Nodes), func(i int) string { return l.Nodes[i].Name })

	// Links: each must name a real node and switch, and a node port can be wired once.
	ports := map[string]int{} // "node:iface" -> index of the first link that used it
	for i, link := range l.Links {
		at := fmt.Sprintf("/links/%d", i)
		if _, ok := nodes[link.Node]; !ok {
			ps.add(at+"/node", "unknown node %q", link.Node)
		}
		if _, ok := switches[link.Switch]; !ok {
			ps.add(at+"/switch", "unknown switch %q", link.Switch)
		}
		if first, dup := ports[link.ID()]; dup {
			ps.add(at+"/iface", "port %s is already wired by /links/%d", link.ID(), first)
		} else {
			ports[link.ID()] = i
		}
	}

	// Impairments: must target a wired port, at most once each.
	impaired := map[string]bool{}
	for i, imp := range l.Impairments {
		at := fmt.Sprintf("/impairments/%d", i)
		id := imp.Node + ":" + imp.Iface
		if _, ok := ports[id]; !ok {
			ps.add(at, "no link for port %s", id)
		}
		if impaired[id] {
			ps.add(at, "port %s already has an impairment", id)
		}
		impaired[id] = true
	}

	// Streams: unique names, real nodes, and no node routed to itself.
	uniqueNames(&ps, "/streams", len(l.Streams), func(i int) string { return l.Streams[i].Name })
	for i, s := range l.Streams {
		at := fmt.Sprintf("/streams/%d", i)
		if _, ok := nodes[s.To.Node]; !ok {
			ps.add(at+"/to/node", "unknown node %q", s.To.Node)
		}
		for j, from := range s.From.Nodes {
			if _, ok := nodes[from]; !ok {
				ps.add(fmt.Sprintf("%s/from/nodes/%d", at, j), "unknown node %q", from)
			}
			if from == s.To.Node {
				ps.add(fmt.Sprintf("%s/from/nodes/%d", at, j), "node %q cannot stream to itself", from)
			}
		}
	}

	if len(ps) > 0 {
		return &ValidationError{Problems: ps}
	}
	return nil
}

// uniqueNames reports duplicate names in a list and returns the set of names.
// name(i) returns the name of element i, so one helper serves every list type.
func uniqueNames(ps *problems, path string, n int, name func(i int) string) map[string]struct{} {
	seen := make(map[string]struct{}, n)
	for i := 0; i < n; i++ {
		nm := name(i)
		if _, dup := seen[nm]; dup {
			ps.add(fmt.Sprintf("%s/%d/name", path, i), "duplicate name %q", nm)
			continue
		}
		seen[nm] = struct{}{}
	}
	return seen
}
