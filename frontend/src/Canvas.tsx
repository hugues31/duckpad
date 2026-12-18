import {
  ConnectionLineType,
  ControlButton,
  Controls,
  MarkerType,
  MiniMap,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  useNodesInitialized,
  useReactFlow,
  useNodesStore,
  useEqualSelector,
  type Connection,
  useNodesState,
  type NodesStore,
} from "@xyflow/react";
import { Maximize, Sparkles, Workflow } from "lucide-react";
import {
  useCallback,
  useEffect,
  useEffectEvent,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import { ActionMenu } from "./ActionMenu";
import { PipelineEdge } from "./CanvasEdge";
import {
  edgeEndpoints,
  orthogonalLanes,
  sameEndpoints,
  socket,
  type EdgeEndpoints,
} from "./canvasEdges";
import { NODE_SHAPE_CENTER, PipelineNode } from "./CanvasNode";
import { showMinimap } from "./canvasResults";
import type { CanvasProps, FocusRequest } from "./canvasTypes";
import ConnectionPalette from "./ConnectionPalette";
import {
  edgesNear,
  planEdgeInsertion,
  type EdgeInsertion,
} from "./edgeInsertion";
import { downstream, DRAG_TYPE, type NodeConnection } from "./graph";
import { findNodePosition, layoutNodes } from "./graphLayout";
import { useT } from "./i18n";
import { colorValue } from "./nodeAppearance";
import { SearchField } from "./Search";
import { blockingDialogShown, typingTarget } from "./searchShortcuts";
import type { FlowEdge, FlowNode } from "./types";
import { useCanvasFrame } from "./useCanvasFrame";
import { useCanvasNodes } from "./useCanvasNodes";
import { useDoubleClickGuard } from "./useDoubleClickGuard";
import { useNodeDragPreview } from "./useNodeDragPreview";
const nodeTypes = { pipeline: PipelineNode };
const edgeTypes = { pipeline: PipelineEdge };
const NO_ENDPOINTS: EdgeEndpoints[] = [];
// Keep listening through saves and undo so keyup events cannot leave modifiers stuck.
const DELETE_KEYS = ["Backspace", "Delete"];
const ENDS = ["source", "sourceHandle", "target", "targetHandle"] as const;
/** A React Flow connection as a saved link: the handles it joins are the ports. */
const savedLink = (connection: Connection): Omit<FlowEdge, "id"> => ({
  source: connection.source,
  source_handle: connection.sourceHandle ?? "",
  target: connection.target,
  target_handle: connection.targetHandle ?? "",
});
function CanvasInner({ ref, ...props }: CanvasProps) {
  const t = useT();
  const [context, setContext] = useState<{
    id: string;
    position: { x: number; y: number };
    trigger: HTMLElement;
  } | null>(null);
  const {
    getNodes,
    getInternalNode,
    getZoom,
    screenToFlowPosition,
    flowToScreenPosition,
  } = useReactFlow();
  const initialized = useNodesInitialized();
  const safeArea = useRef<HTMLDivElement>(null);
  const viewportTouched = useRef(false);
  const dragPreview = useNodeDragPreview(props);
  useImperativeHandle(ref, () => ({
    previewDrag: dragPreview.previewDrag,
    newNodePosition: (graphNodes) => {
      const rendered = new Map(getNodes().map((node) => [node.id, node]));
      const area = safeArea.current?.getBoundingClientRect();
      const start = area && screenToFlowPosition({ x: area.left, y: area.top });
      const end =
        area && screenToFlowPosition({ x: area.right, y: area.bottom });
      return findNodePosition(
        graphNodes.map((node) => ({
          ...node,
          position: rendered.get(node.id)?.position ?? node.position,
          measured: rendered.get(node.id)?.measured,
        })),
        {
          selected: props.selected,
          visible:
            start && end
              ? {
                  ...start,
                  width: end.x - start.x,
                  height: end.y - start.y,
                }
              : undefined,
        },
      );
    },
  }));
  const lastFit = useRef("");
  const [query, setQuery] = useState("");
  const [focus, setFocus] = useState<Omit<FocusRequest, "key"> | null>(
    props.focusRequest ?? null,
  );
  // Each new request from the page focuses its node once.
  const [handledRequest, setHandledRequest] = useState(props.focusRequest);
  if (props.focusRequest !== handledRequest) {
    setHandledRequest(props.focusRequest);
    if (props.focusRequest) setFocus(props.focusRequest);
  }
  const { frame, fitGraph, revealNodes } = useCanvasFrame(
    safeArea,
    focus,
    viewportTouched,
  );
  // The path of a lineage is the map of its panel: it comes into view once, when
  // a part of it lies outside the unobscured canvas.
  const { lineage, prefix } = props;
  const lineagePath = useMemo(
    () =>
      lineage
        ? props.nodes
            .filter((node) =>
              Object.keys(lineage).some(
                (key) =>
                  key === prefix + node.id ||
                  key.startsWith(prefix + node.id + "::"),
              ),
            )
            .map((node) => node.id)
            .join("\n")
        : "",
    [lineage, prefix, props.nodes],
  );
  const revealed = useRef("");
  useEffect(() => {
    if (!lineagePath) revealed.current = "";
    if (
      !lineagePath ||
      revealed.current === lineagePath ||
      !initialized ||
      !frame.width ||
      !frame.height
    )
      return;
    revealed.current = lineagePath;
    if (revealNodes(lineagePath.split("\n"))) viewportTouched.current = true;
  }, [lineagePath, initialized, frame, revealNodes]);
  const [pendingConnection, setPendingConnection] = useState<{
    endpoint: Omit<NodeConnection, "port">;
    position: { x: number; y: number };
    screen: { x: number; y: number };
  } | null>(null);
  const closeConnectionPalette = useCallback(
    () => setPendingConnection(null),
    [],
  );
  /** Whether a link would make its target read its own data, which cannot run. */
  const cyclic = (link: {
    source: string;
    sourceHandle?: string | null;
    target: string;
    targetHandle?: string | null;
  }) =>
    downstream(
      { nodes: props.nodes, edges: props.edges },
      props.components,
      link.target,
      link.targetHandle ?? "",
    )(link.source, link.sourceHandle ?? "");
  const reconnecting = useRef(false);
  const flow = useRef<HTMLDivElement>(null);
  const [insertionEdge, setInsertionEdge] = useState<string | null>(null);
  useEffect(() => {
    const clear = () => setInsertionEdge(null);
    document.addEventListener("dragend", clear);
    document.addEventListener("drop", clear);
    return () => {
      document.removeEventListener("dragend", clear);
      document.removeEventListener("drop", clear);
    };
  }, []);
  const insertionAt = (node: FlowNode, point: { x: number; y: number }) => {
    if (props.readOnly) return;
    // This runs on every drag frame: only the links under the node are planned.
    for (const id of edgesNear(flow.current, point, getZoom())) {
      const edge = props.edges.find((item) => item.id === id);
      const plan = edge && planEdgeInsertion(props, node, edge);
      if (plan) return plan;
    }
  };
  const draggedInsertion = (moved: PipelineNode[]) => {
    if (moved.length !== 1) return;
    const node = props.nodes.find((item) => item.id === moved[0].id);
    if (!node) return;
    return insertionAt(
      node,
      flowToScreenPosition({
        x: moved[0].position.x + NODE_SHAPE_CENTER.x,
        y: moved[0].position.y + NODE_SHAPE_CENTER.y,
      }),
    );
  };
  useDoubleClickGuard(flow, props.onOpen);
  const displayNodes = useCanvasNodes(props);
  const [nodes, setNodes, onNodesChange] = useNodesState(displayNodes);
  const matches = useMemo(() => {
    const terms = query.trim().toLocaleLowerCase().split(/\s+/);
    if (!query.trim()) return [];
    return displayNodes.filter((node, index) => {
      const source = props.nodes[index];
      const text = [
        node.id,
        node.data.label,
        t(node.data.kind),
        source.template,
        source.component,
      ]
        .join(" ")
        .toLocaleLowerCase();
      return terms.every((term) => text.includes(term));
    });
  }, [query, displayNodes, props.nodes, t]);
  if (pendingConnection) {
    // Close the palette once its endpoint is gone or the graph became read-only.
    const { nodeId, handleId, handleType } = pendingConnection.endpoint;
    const origin = displayNodes.find((node) => node.id === nodeId);
    const ports = origin?.data[handleType === "source" ? "outputs" : "inputs"];
    if (props.readOnly || !ports?.includes(handleId))
      setPendingConnection(null);
  }
  const [pendingMoves, setPendingMoves] = useState(
    new Map<string, { position: FlowNode["position"] }>(),
  );
  const previousSelected = useRef(props.selected);
  // React Flow removes deleted nodes locally before the save; a failed save
  // leaves the snapshot unchanged, so restore the nodes explicitly.
  const [restore, setRestore] = useState(0);
  useEffect(() => {
    const selectionChanged = previousSelected.current !== props.selected;
    previousSelected.current = props.selected;
    setNodes((previous) =>
      displayNodes.map((node) => {
        const old = previous.find((item) => item.id === node.id);
        return {
          ...old,
          ...node,
          position: old?.dragging
            ? old.position
            : (pendingMoves.get(node.id)?.position ?? node.position),
          selected: selectionChanged
            ? node.selected
            : (old?.selected ?? node.selected),
        };
      }),
    );
  }, [displayNodes, props.selected, pendingMoves, restore, setNodes]);
  useEffect(() => {
    if (!initialized || !frame.width || !frame.height) return;
    const layout = [
      frame.x,
      frame.y,
      frame.width,
      frame.height,
      props.nodes.length,
    ].join(":");
    if (lastFit.current === layout) return;
    lastFit.current = layout;
    // Polls and node measurements must never undo a user's pan or zoom.
    if (!viewportTouched.current) fitGraph();
  }, [initialized, frame, props.nodes.length, fitGraph]);
  const { onSelection } = props;
  const selectionChanged = useCallback(
    ({ nodes }: { nodes: PipelineNode[] }) =>
      onSelection(nodes.map((n) => n.id)),
    [onSelection],
  );
  const edgeStyle = props.edgeStyle ?? "curved";
  // Right-angled links get separate vertical lanes from the measured socket positions.
  const endpoints = useNodesStore(
    useEqualSelector(
      (state: NodesStore) =>
        edgeStyle === "orthogonal"
          ? edgeEndpoints(state.nodeLookup, props.edges)
          : NO_ENDPOINTS,
      sameEndpoints,
    ),
  );
  const lanes = useMemo(() => orthogonalLanes(endpoints), [endpoints]);
  const [hovered, setHovered] = useState<string | null>(null);
  const [selectedEdges, setSelectedEdges] = useState(new Set<string>());
  const dismissSelection = useEffectEvent((event: KeyboardEvent) => {
    if (
      event.key !== "Escape" ||
      event.defaultPrevented ||
      event.isComposing ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      blockingDialogShown()
    )
      return;
    event.preventDefault();
    if (props.onDismiss?.()) {
      // React Flow has already cleared a focused node: the selection outlives the panel.
      setNodes((current) =>
        current.map((node) => ({
          ...node,
          selected: node.id === props.selected,
        })),
      );
      return;
    }
    setFocus(null);
    setNodes((current) =>
      current.map((node) => ({ ...node, selected: false })),
    );
    setSelectedEdges(new Set());
    props.onSelect(null);
  });
  useEffect(() => {
    document.addEventListener("keydown", dismissSelection);
    return () => document.removeEventListener("keydown", dismissSelection);
  }, []);
  const edges = useMemo(() => {
    const selected = new Set(
      nodes.filter((node) => node.selected).map((node) => node.id),
    );
    const phases = new Map(
      nodes.map((node) => [node.id, node.data.progress?.phase]),
    );
    const drawn = props.edges.map((e): PipelineEdge => {
      const connected = selected.has(e.source) || selected.has(e.target);
      const pointed = hovered === e.source || hovered === e.target;
      const edgeSelected = selectedEdges.has(e.id);
      // During a run, data flows into executing nodes along the links already done.
      const target = phases.get(e.target);
      const flowing = target === "running";
      const travelled =
        phases.get(e.source) === "done" &&
        (target === "done" || target === "running");
      const traced =
        props.lineage &&
        [e.source, e.target].every((id) =>
          Object.entries(props.lineage!).some(
            ([key, item]) =>
              !["unreached", "unknown"].includes(item.state || "") &&
              (key === props.prefix + id ||
                key.startsWith(props.prefix + id + "::")),
          ),
        );
      const highlighted =
        traced ||
        edgeSelected ||
        connected ||
        pointed ||
        flowing ||
        travelled ||
        insertionEdge === e.id;
      const rowImpact =
        traced && Object.values(props.lineage || {}).some((item) => item.state);
      return {
        id: e.id,
        source: e.source,
        sourceHandle: e.source_handle,
        target: e.target,
        targetHandle: e.target_handle,
        selected: edgeSelected,
        type: "pipeline",
        data: { style: edgeStyle, lane: lanes.get(e.id) },
        animated: connected || flowing,
        className:
          [
            props.lineage &&
              (traced
                ? rowImpact
                  ? "row-impact-travelled"
                  : "lineage-traced"
                : "lineage-dimmed"),
            connected && "node-connected",
            pointed && "node-hovered",
            flowing && "is-flowing",
            highlighted && "highlighted",
            insertionEdge === e.id && "insertion-target",
          ]
            .filter(Boolean)
            .join(" ") || undefined,
        markerEnd: highlighted
          ? {
              type: MarkerType.ArrowClosed,
              color: rowImpact ? "var(--success)" : "var(--accent)",
              width: 14,
              height: 14,
            }
          : undefined,
      };
    });
    // Links leaving one output share the spot that drags their end: the
    // selected link is drawn last, so it is the one that moves.
    return [
      ...drawn.filter((edge) => !edge.selected),
      ...drawn.filter((edge) => edge.selected),
    ];
  }, [
    props.lineage,
    props.prefix,
    props.edges,
    nodes,
    hovered,
    edgeStyle,
    lanes,
    selectedEdges,
    insertionEdge,
  ]);
  const persistPositions = async (
    moved: FlowNode[],
    insertion?: EdgeInsertion,
  ) => {
    const pending = new Map(
      moved.map((node) => [node.id, { position: node.position }]),
    );
    // Keep local positions through both the write and its snapshot refresh.
    setPendingMoves((current) => new Map([...current, ...pending]));
    setNodes((current) =>
      current.map((node) => ({
        ...node,
        position: pending.get(node.id)?.position ?? node.position,
      })),
    );
    try {
      await props.onMove(moved, insertion);
    } catch {
      // The workspace reports the error and refreshes the saved graph.
    } finally {
      setPendingMoves((current) => {
        const next = new Map(current);
        for (const [id, move] of pending) {
          // An earlier save must not discard a more recent local move.
          if (next.get(id) === move) next.delete(id);
        }
        return next;
      });
    }
  };
  const arrangeGraph = () => {
    if (props.readOnly || !initialized || !nodes.length) return;
    const arranged = layoutNodes(getNodes(), props.edges, (id, port, type) => {
      const handle = socket(getInternalNode(id), type, port);
      return handle && handle.y + handle.height / 2;
    });
    const positions = new Map(arranged.map((node) => [node.id, node.position]));
    void persistPositions(
      props.nodes.map((node) => ({
        ...node,
        position: positions.get(node.id)!,
      })),
    );
    viewportTouched.current = false;
    fitGraph(arranged);
  };
  return (
    <>
      {dragPreview.preview}
      <div className="canvas-safe-area" ref={safeArea} aria-hidden="true" />
      <div
        className="canvas-search"
        style={{
          left: frame.x,
          top: frame.y,
          width: Math.min(300, Math.max(0, frame.width)),
        }}
      >
        <SearchField
          label={t("searchNodes")}
          shortcut="f"
          query={query}
          onQuery={setQuery}
          options={matches.map((node) => ({
            key: node.id,
            label: node.data.label,
            detail: `${t(node.data.kind)} · ${node.id}`,
          }))}
          onSelect={(index) => {
            const id = matches[index].id;
            props.onSelect(id);
            setNodes((nodes) =>
              nodes.map((node) => ({ ...node, selected: node.id === id })),
            );
            setFocus({ id });
          }}
        />
      </div>
      <ReactFlow
        ref={flow}
        nodesDraggable={!props.readOnly}
        nodesConnectable={!props.readOnly}
        edgesReconnectable={!props.readOnly}
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        connectionLineType={
          edgeStyle === "orthogonal"
            ? ConnectionLineType.SmoothStep
            : ConnectionLineType.Bezier
        }
        onNodesChange={onNodesChange}
        onEdgesChange={(changes) => {
          setSelectedEdges((current) => {
            const next = new Set(current);
            for (const change of changes) {
              // A deleted link restored by Undo or a failed save comes back unselected.
              if (change.type === "remove") next.delete(change.id);
              if (change.type !== "select") continue;
              if (change.selected) next.add(change.id);
              else next.delete(change.id);
            }
            return next;
          });
        }}
        onEdgeClick={() => {
          setFocus(null);
          props.onSelect(null);
        }}
        onNodeMouseEnter={(_, node) => setHovered(node.id)}
        onNodeMouseLeave={() => setHovered(null)}
        onMoveStart={(event) => {
          if (event) {
            viewportTouched.current = true;
            setFocus(null);
            closeConnectionPalette();
          }
        }}
        onNodeDragStart={() => {
          viewportTouched.current = true;
        }}
        onNodeDrag={(_, __, moved) => {
          setInsertionEdge(draggedInsertion(moved)?.edge.id ?? null);
        }}
        onNodeClick={(event, node) => {
          setFocus(null);
          if (!event.shiftKey) props.onSelect(node.id);
          // A warning badge opens the node's results on its log, a Failed badge on its error.
          const badge = event.shiftKey
            ? null
            : (event.target as Element).closest(
                ".warning-badge, .node-status.failed",
              );
          if (badge?.matches(".warning-badge")) props.onWarnings?.(node.id);
          else if (badge) props.onFailure?.(node.id);
        }}
        onPaneClick={() => {
          setFocus(null);
          props.onSelect(null);
        }}
        onNodeContextMenu={(event, node) => {
          // On a read-only branch, every action of this menu is disabled.
          if (props.readOnly) return;
          event.preventDefault();
          props.onSelect(node.id);
          setContext({
            id: node.id,
            position: { x: event.clientX, y: event.clientY },
            trigger: event.currentTarget as HTMLElement,
          });
        }}
        isValidConnection={(connection) => !cyclic(connection)}
        onConnect={
          props.readOnly
            ? undefined
            : (connection: Connection) => props.onConnect(savedLink(connection))
        }
        onConnectStart={closeConnectionPalette}
        onReconnectStart={() => {
          reconnecting.current = true;
        }}
        onReconnect={(edge, connection) => {
          // An end dropped back on its own port changes nothing.
          const moved = ENDS.some((end) => edge[end] !== connection[end]);
          if (!props.readOnly && moved)
            props.onReconnect(edge.id, savedLink(connection));
        }}
        onReconnectEnd={(event, edge, _, connection) => {
          reconnecting.current = false;
          // Invalid handles can be transparent to pointer hit testing while dragging.
          if (props.readOnly || connection.isValid || connection.toHandle)
            return;
          const pointer =
            "changedTouches" in event ? event.changedTouches[0] : event;
          if (!pointer) return;
          // Only dropping on empty canvas disconnects a link. Invalid ports,
          // node bodies and controls keep the saved connection intact.
          const target = document.elementFromPoint(
            pointer.clientX,
            pointer.clientY,
          );
          if (!target?.classList.contains("react-flow__pane")) return;
          // Like a link deleted from the keyboard, Undo restores it unselected.
          setSelectedEdges((current) => {
            const next = new Set(current);
            next.delete(edge.id);
            return next;
          });
          void props.onDelete([], [edge.id]).catch(() => {
            // The workspace reports the error; edges still use the saved graph.
          });
        }}
        onConnectEnd={(event, connection) => {
          // A new or moved link released on a port that refuses it explains why.
          const { fromHandle: from, toHandle: to } = connection;
          if (!connection.isValid && from && to && from.type !== to.type) {
            const [source, target] =
              from.type === "source" ? [from, to] : [to, from];
            const refused = cyclic({
              source: source.nodeId,
              sourceHandle: source.id,
              target: target.nodeId,
              targetHandle: target.id,
            });
            if (refused && !props.readOnly) props.onCycle();
          }
          if (
            props.readOnly ||
            reconnecting.current ||
            connection.isValid ||
            !connection.fromNode ||
            !connection.fromHandle?.id
          )
            return;
          const pointer =
            "changedTouches" in event ? event.changedTouches[0] : event;
          if (!pointer) return;
          const screen = { x: pointer.clientX, y: pointer.clientY };
          // Touch events retain the starting handle as their target.
          const target = document.elementFromPoint(screen.x, screen.y);
          if (!target?.classList.contains("react-flow__pane")) return;
          viewportTouched.current = true;
          setPendingConnection({
            endpoint: {
              nodeId: connection.fromNode.id,
              handleId: connection.fromHandle.id,
              handleType: connection.fromHandle.type,
            },
            position: screenToFlowPosition(screen),
            screen,
          });
        }}
        onNodeDragStop={(_, __, moved) => {
          const insertion = draggedInsertion(moved);
          setInsertionEdge(null);
          void persistPositions(
            moved.map((n) => ({
              ...props.nodes.find((x) => x.id === n.id)!,
              position: n.position,
            })),
            insertion,
          );
        }}
        onBeforeDelete={async () =>
          !props.readOnly &&
          !pendingConnection &&
          !context &&
          !document.activeElement?.closest('[role="menu"]') &&
          !blockingDialogShown() &&
          !typingTarget(document.activeElement)
        }
        onDelete={({ nodes, edges }) => {
          if (props.readOnly) return;
          props
            .onDelete(
              nodes.map((n) => n.id),
              edges.map((e) => e.id),
            )
            .catch(() => setRestore((value) => value + 1));
        }}
        onSelectionChange={selectionChanged}
        onDragOver={(event) => {
          if (props.readOnly) return;
          event.preventDefault();
          // Files and palette items add nodes: show the copy cursor.
          event.dataTransfer.dropEffect = "copy";
          const node = dragPreview.node;
          setInsertionEdge(
            (node &&
              insertionAt(node, { x: event.clientX, y: event.clientY })?.edge
                .id) ??
              null,
          );
        }}
        onDragLeave={(event) => {
          // Moving between the canvas's own elements also fires dragleave.
          if (!event.currentTarget.contains(event.relatedTarget as Node | null))
            setInsertionEdge(null);
        }}
        onDrop={(event) => {
          if (props.readOnly) return;
          event.preventDefault();
          if (event.dataTransfer.files.length) {
            props.onFiles?.(
              Array.from(event.dataTransfer.files),
              screenToFlowPosition({ x: event.clientX, y: event.clientY }),
            );
            return;
          }
          try {
            const value = JSON.parse(event.dataTransfer.getData(DRAG_TYPE));
            const position = screenToFlowPosition({
              x: event.clientX,
              y: event.clientY,
            });
            viewportTouched.current = true;
            const insertion = insertionAt(
              {
                id: "",
                params: {},
                position,
                ...(value.kind === "component"
                  ? { component: value.id }
                  : { template: value.id }),
              },
              { x: event.clientX, y: event.clientY },
            );
            props.onAdd(
              value.kind,
              value.id,
              {
                x: position.x - NODE_SHAPE_CENTER.x,
                y: position.y - NODE_SHAPE_CENTER.y,
              },
              undefined,
              insertion,
            );
          } catch {
            // Ignore drops that are not palette items.
          }
        }}
        ariaLabelConfig={{
          "controls.ariaLabel": t("canvasControls"),
          "controls.zoomIn.ariaLabel": t("zoomIn"),
          "controls.zoomOut.ariaLabel": t("zoomOut"),
          "controls.fitView.ariaLabel": t("fitView"),
          "minimap.ariaLabel": t("minimap"),
        }}
        minZoom={0.1}
        maxZoom={1.8}
        elevateEdgesOnSelect={false}
        connectionRadius={28}
        reconnectRadius={16}
        deleteKeyCode={DELETE_KEYS}
        selectionKeyCode="Shift"
        multiSelectionKeyCode="Shift"
        proOptions={{ hideAttribution: true }}
      >
        <Panel position="bottom-left" className="canvas-control-groups">
          <Controls
            showInteractive={false}
            showFitView={false}
            onZoomIn={() => {
              viewportTouched.current = true;
            }}
            onZoomOut={() => {
              viewportTouched.current = true;
            }}
          >
            <ControlButton
              onClick={() => {
                viewportTouched.current = false;
                fitGraph();
              }}
              title={t("fitView")}
              aria-label={t("fitView")}
            >
              <Maximize />
            </ControlButton>
          </Controls>
          <div
            className="canvas-layout-controls"
            role="group"
            aria-label={t("autoLayout")}
          >
            <ControlButton
              onClick={arrangeGraph}
              disabled={props.readOnly || !initialized || !nodes.length}
              title={t("autoLayout")}
              aria-label={t("autoLayout")}
            >
              <Workflow style={{ fill: "none" }} />
            </ControlButton>
          </div>
        </Panel>
        {showMinimap(frame.width, frame.height) && (
          <MiniMap
            pannable
            zoomable
            nodeColor={(n) =>
              colorValue(n.data.color as string | undefined) ??
              (n.data.kind === "source" || n.data.kind === "export"
                ? "#4a8aff"
                : n.data.kind === "component"
                  ? "#9d91df"
                  : "#a4a4ac")
            }
            maskColor="var(--minimap-mask)"
          />
        )}
        {!nodes.length && (
          <div className="canvas-empty">
            <Sparkles size={30} />
            <h2>{t("noNodes")}</h2>
            <p>{t("noNodesHint")}</p>
          </div>
        )}
      </ReactFlow>
      {context && props.nodes.some((node) => node.id === context.id) && (
        <ActionMenu
          label={t("nodeActions")}
          items={props.actionsFor(context.id)}
          position={context.position}
          onClose={() => {
            setContext(null);
            context.trigger.focus();
          }}
        />
      )}
      {pendingConnection && !props.readOnly && (
        <ConnectionPalette
          parsed={props.parsed}
          components={props.components}
          excludedComponents={props.excludedComponents}
          handleType={pendingConnection.endpoint.handleType}
          screen={pendingConnection.screen}
          onClose={closeConnectionPalette}
          onChoose={(kind, id, port) => {
            props.onAdd(kind, id, pendingConnection.position, {
              ...pendingConnection.endpoint,
              port,
            });
            closeConnectionPalette();
          }}
        />
      )}
    </>
  );
}
export default function Canvas(props: CanvasProps) {
  return (
    <ReactFlowProvider key={props.viewKey}>
      <CanvasInner {...props} />
    </ReactFlowProvider>
  );
}
