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

import { toGraph, type LabNodeData, type PortRate, type SwitchData, type Topology } from "./graph";

function LabNode({ data }: NodeProps) {
  const d = data as LabNodeData;
  return (
    <div className={`topo-node ${d.health}`} data-testid={`node-${d.name}`}>
      <Handle type="source" position={Position.Left} id="left" />
      <Handle type="source" position={Position.Right} id="right" />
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
      <Handle type="target" position={Position.Left} id="left" />
      <Handle type="target" position={Position.Right} id="right" />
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
