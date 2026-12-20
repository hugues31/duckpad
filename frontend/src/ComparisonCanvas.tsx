import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  ReactFlowProvider,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
  useReactFlowStoreApi,
  useUpdateNodeInternals,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { memo, useEffect, useMemo, useRef } from "react";
import { PipelineEdge } from "./CanvasEdge";
import { PipelineNodeView, type PipelineNode } from "./CanvasNode";
import type { SceneEdge, SceneNode } from "./comparisonModel";
import { countLabel, useT, type Translate } from "./i18n";
import { nodeIconKind } from "./nodeAppearance";
import type { EdgeStyle } from "./types";

type ComparedData = {
  view: PipelineNode["data"];
  scene: SceneNode;
};
type ComparedNode = Node<ComparedData, "compared">;

/** The change a node shows above its shape, as a word and a sign readable without color. */
function badgeOf(scene: SceneNode, t: Translate) {
  if (scene.conflict)
    return { tone: "conflict", text: `! ${t("mergeConflict")}` };
  if (scene.status === "added")
    return { tone: "added", text: `+ ${t("added")}` };
  if (scene.status === "removed")
    return { tone: "removed", text: `− ${t("removed")}` };
  if (scene.status === "modified")
    return { tone: "modified", text: `~ ${t("modified")}` };
  if (scene.inside)
    return {
      tone: "modified",
      text: countLabel(t, scene.inside, "changeInsideOne", "changeInsideMany"),
    };
  if (scene.status === "moved")
    return { tone: "moved", text: t("changeMoved") };
  if (scene.impacted) return { tone: "impacted", text: t("mayChange") };
  return null;
}

const ComparedNodeView = memo(function ComparedNodeView({
  id,
  data,
  selected,
}: NodeProps<ComparedNode>) {
  const t = useT();
  const updateNodeInternals = useUpdateNodeInternals();
  // As on the canvas: Before/After can change a node's shape as well as its ports.
  const ports = JSON.stringify([
    data.view.kind,
    data.view.inputs,
    data.view.outputs,
  ]);
  useEffect(() => {
    updateNodeInternals(id);
  }, [id, ports, updateNodeInternals]);
  const { scene } = data;
  const badge = badgeOf(scene, t);
  const tone = scene.conflict
    ? "conflict"
    : scene.status !== "unchanged"
      ? scene.status
      : scene.inside
        ? "modified"
        : scene.impacted
          ? "impacted"
          : "unchanged";
  return (
    <div
      className={`compared-node tone-${tone}${scene.ghost ? " is-ghost" : ""}`}
      data-change={tone}
    >
      {badge && (
        <span className={`change-badge ${badge.tone}`}>{badge.text}</span>
      )}
      <PipelineNodeView data={data.view} selected={selected} />
    </div>
  );
});

const nodeTypes = { compared: ComparedNodeView };
const edgeTypes = { pipeline: PipelineEdge };
const EDGE_COLORS: Record<string, string> = {
  added: "var(--success)",
  removed: "var(--danger)",
  modified: "var(--warning)",
};

function SceneFlow({
  nodes: scene,
  edges: links,
  selected,
  focus,
  viewKey,
  edgeStyle,
  onSelect,
  onOpen,
}: ComparisonCanvasProps) {
  const t = useT();
  const { fitView, getNodesBounds, getViewport } = useReactFlow();
  const { viewportStore } = useReactFlowStoreApi();
  const initialized = useNodesInitialized();
  const connected = useMemo(
    () =>
      new Set(
        links.map((link) => `${link.edge.source}\0${link.edge.source_handle}`),
      ),
    [links],
  );
  // Built once per scene: a selection then re-renders only the nodes it changes.
  const shown = useMemo(
    (): ComparedNode[] =>
      scene.map((item) => ({
        id: item.node.id,
        type: "compared",
        position: item.node.position || { x: 0, y: 0 },
        className: item.ghost ? "ghost" : undefined,
        data: {
          scene: item,
          view: {
            fullNode: item.node.id,
            label: item.label,
            kind: item.signature.kind,
            inputs: item.signature.inputs,
            missingInputs: [],
            outputs: item.signature.outputs,
            connectedOutputs: item.signature.outputs.filter((port) =>
              connected.has(`${item.node.id}\0${port}`),
            ),
            status: "",
            icon: nodeIconKind(item.node),
            muted: item.node.muted,
            warnings: 0,
            ...(item.signature.kind === "component"
              ? {}
              : {
                  declaredIcon: item.signature.definition?.icon,
                  color: item.signature.definition?.color,
                }),
          },
        },
      })),
    [scene, connected],
  );
  const nodes = useMemo(
    () =>
      shown.map((node) => ({
        ...node,
        selected: node.data.scene.entity === selected,
      })),
    [shown, selected],
  );
  // React Flow measures the nodes it holds; the scene replaces them, keeping their sizes.
  const [flowNodes, setFlowNodes, onNodesChange] = useNodesState(nodes);
  useEffect(() => {
    setFlowNodes((current) => {
      const measured = new Map(current.map((item) => [item.id, item]));
      return nodes.map((node) => ({ ...measured.get(node.id), ...node }));
    });
  }, [nodes, setFlowNodes]);
  const selectedNode = scene.find((item) => item.entity === selected)?.node.id;
  const edges = useMemo(
    () =>
      links.map((link) => {
        const color = EDGE_COLORS[link.status];
        const highlighted =
          link.entity === selected ||
          link.edge.source === selectedNode ||
          link.edge.target === selectedNode;
        return {
          id: link.edge.id,
          type: "pipeline" as const,
          source: link.edge.source,
          sourceHandle: link.edge.source_handle,
          target: link.edge.target,
          targetHandle: link.edge.target_handle,
          data: { style: edgeStyle },
          selected: link.entity === selected,
          className: [
            "compared-edge",
            `tone-${link.status}`,
            link.ghost && "is-ghost",
            highlighted && "highlighted",
          ]
            .filter(Boolean)
            .join(" "),
          style: color
            ? {
                stroke: color,
                strokeWidth: link.entity === selected ? 3 : 2,
                strokeDasharray: link.status === "removed" ? "6 5" : undefined,
              }
            : undefined,
          markerEnd:
            color || highlighted
              ? {
                  type: MarkerType.ArrowClosed,
                  color: color || "var(--accent)",
                  width: 14,
                  height: 14,
                }
              : undefined,
        };
      }),
    [links, selected, selectedNode, edgeStyle],
  );
  // Each scope and version opens framed as a whole.
  useEffect(() => {
    if (!initialized) return;
    void fitView({ padding: 0.12, maxZoom: 1 });
  }, [viewKey, initialized, fitView]);
  // An element chosen in the list comes into view, once per request.
  const focused = useRef<number | null>(null);
  useEffect(() => {
    if (!initialized || !focus || focused.current === focus.key) return;
    const target = scene.find((item) => item.entity === focus.entity);
    const link = links.find((item) => item.entity === focus.entity);
    const ids = target
      ? [target.node.id]
      : link
        ? [link.edge.source, link.edge.target]
        : [];
    // Wait for the scope holding the element, when the request opens it.
    if (!ids.length) return;
    focused.current = focus.key;
    // The flow around the element stays in view: an element already shown
    // does not move it, and one out of view comes in without zooming in.
    const bounds = getNodesBounds(ids);
    const { x, y, zoom } = getViewport();
    const { width, height } = viewportStore.getState();
    const margin = 24;
    const left = bounds.x * zoom + x;
    const top = bounds.y * zoom + y;
    if (
      left >= margin &&
      top >= margin &&
      left + bounds.width * zoom <= width - margin &&
      top + bounds.height * zoom <= height - margin
    )
      return;
    void fitView({
      nodes: ids.map((id) => ({ id })),
      padding: 0.45,
      maxZoom: zoom,
      duration: 300,
    });
  }, [
    focus,
    initialized,
    fitView,
    getNodesBounds,
    getViewport,
    viewportStore,
    scene,
    links,
  ]);
  return (
    <ReactFlow
      nodes={flowNodes}
      onNodesChange={onNodesChange}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      nodesDraggable={false}
      nodesConnectable={false}
      edgesReconnectable={false}
      deleteKeyCode={null}
      selectionKeyCode={null}
      multiSelectionKeyCode={null}
      onNodeClick={(_, node) => onSelect(node.data.scene.entity)}
      onEdgeClick={(_, edge) =>
        onSelect(links.find((link) => link.edge.id === edge.id)?.entity || null)
      }
      onNodeDoubleClick={(_, node) => {
        if (node.data.scene.node.component) onOpen(node.data.scene);
      }}
      onPaneClick={() => onSelect(null)}
      minZoom={0.1}
      maxZoom={2}
      proOptions={{ hideAttribution: true }}
      ariaLabelConfig={{
        "controls.ariaLabel": t("canvasControls"),
        "controls.zoomIn.ariaLabel": t("zoomIn"),
        "controls.zoomOut.ariaLabel": t("zoomOut"),
        "controls.fitView.ariaLabel": t("fitView"),
        "node.a11yDescription.default": t("readOnlyGraph"),
        "edge.a11yDescription.default": t("readOnlyGraph"),
      }}
    >
      <Background />
      <Controls showInteractive={false} position="bottom-left" />
    </ReactFlow>
  );
}

interface ComparisonCanvasProps {
  nodes: SceneNode[];
  edges: SceneEdge[];
  /** The selected entity, highlighted on the canvas. */
  selected: string | null;
  /** A request to bring an entity into view, new for each request. */
  focus: { entity: string; key: number } | null;
  /** Changes when the scope or the version shown changes: the graph is framed again. */
  viewKey: string;
  edgeStyle?: EdgeStyle;
  onSelect: (entity: string | null) => void;
  /** Open a component instance, to see the changes inside it. */
  onOpen: (node: SceneNode) => void;
}

/** The compared flow, drawn with the canvas's nodes, each marked with its change. */
export default function ComparisonCanvas(props: ComparisonCanvasProps) {
  const t = useT();
  return (
    <div className="comparison-canvas" aria-label={t("comparedFlow")}>
      <ReactFlowProvider>
        <SceneFlow {...props} />
      </ReactFlowProvider>
    </div>
  );
}
