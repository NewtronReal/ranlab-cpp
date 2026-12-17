import "@xyflow/react/dist/style.css";

import {
  Background,
  Controls,
  Handle,
  Position,
  ReactFlow,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import { useMemo } from "react";

import {
  handleTop,
  toGraph,
  type LabNodeData,
  type PortRate,
  type SwitchData,
  type Topology,
} from "./graph";

function LabNode({ data }: NodeProps) {
  const d = data as LabNodeData;
  return (
    <div className={`topo-node ${d.health}`} data-testid={`node-${d.name}`}>
      {Array.from({ length: Math.max(d.ports, 1) }, (_, i) => (
        <Handle
          key={i}
          type="source"
          id={`port-${i}`}
          position={d.side === "left" ? Position.Right : Position.Left}
          style={{ top: handleTop(i, d.ports) }}
        />
      ))}
      <span className={`dot ${d.health}`} aria-label={d.health} />
      <a className="nodrag" href={`#/labs/${encodeURIComponent(d.lab)}/nodes/${encodeURIComponent(d.name)}`}>
        <strong>{d.name}</strong>
      </a>
      {d.detail ? <div className="small muted">{d.detail}</div> : null}
    </div>
  );
}

function SwitchNode({ data }: NodeProps) {
  const d = data as SwitchData;
  return (
    <div className={`topo-switch ${d.health}`} data-testid={`switch-${d.name}`}>
      {(["left", "right"] as const).flatMap((side) =>
        Array.from({ length: d[side] }, (_, i) => (
          <Handle
            key={`${side}-${i}`}
            type="target"
            id={`${side}-${i}`}
            position={side === "left" ? Position.Left : Position.Right}
            style={{ top: handleTop(i, d[side]) }}
          />
        )),
      )}
      <strong>{d.name}</strong>
      <div className="small muted">{d.bridge ?? "not created"}</div>
    </div>
  );
}

const nodeTypes: NodeTypes = { labNode: LabNode, switch: SwitchNode };

export function TopologyView({
  topology,
  rates,
}: {
  topology: Topology;
  rates: Record<string, PortRate>;
}) {
  const { nodes, edges } = useMemo(() => toGraph(topology, rates), [topology, rates]);
  return (
    <div className="topology" aria-label={`topology of ${topology.lab}`}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        nodesConnectable={false}
        proOptions={{ hideAttribution: false }}
      >
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
