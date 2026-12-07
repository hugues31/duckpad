import { useId } from "react";
import { Layers, Loader2, Search, Waypoints } from "lucide-react";
import Combobox from "./Combobox";
import { useT } from "./i18n";
import { displayNodeName, type NodeNames } from "./nodeNames";

export type ScopeMode = "project" | "node";

/**
 * A Job runs the whole project or one node with its upstream nodes. The two
 * modes are distinct choices; only the node mode offers a node list.
 */
export default function JobScopeField({
  mode,
  node,
  nodes,
  pending,
  onMode,
  onNode,
}: {
  mode: ScopeMode;
  node: string;
  nodes: NodeNames | null | undefined;
  pending: boolean;
  onMode: (mode: ScopeMode) => void;
  onNode: (node: string) => void;
}) {
  const t = useT();
  const id = useId();
  const choices = [
    {
      value: "project" as const,
      Icon: Layers,
      label: t("jobWholeProject"),
      hint: t("jobWholeProjectHint"),
    },
    {
      value: "node" as const,
      Icon: Waypoints,
      label: t("jobScopeNode"),
      hint: t("jobScopeNodeHint"),
    },
  ];
  return (
    <fieldset className="field job-scope">
      <legend>{t("jobScope")}</legend>
      <div className="scope-choices">
        {choices.map(({ value, Icon, label, hint }) => (
          <label className="branch-revision" key={value}>
            <input
              type="radio"
              name="job-scope-mode"
              checked={mode === value}
              onChange={() => onMode(value)}
              aria-label={label}
              aria-describedby={`${id}-${value}`}
            />
            <Icon size={16} aria-hidden="true" />
            <span>
              <strong>{label}</strong>
              <small id={`${id}-${value}`}>{hint}</small>
            </span>
          </label>
        ))}
      </div>
      {mode === "node" && (
        <NodePicker
          nodes={nodes}
          value={node}
          pending={pending}
          onSelect={onNode}
        />
      )}
    </fieldset>
  );
}

/** A searchable choice among the nodes of the Job version. */
function NodePicker({
  nodes,
  value,
  pending,
  onSelect,
}: {
  nodes: NodeNames | null | undefined;
  value: string;
  pending: boolean;
  onSelect: (node: string) => void;
}) {
  const t = useT();
  return (
    <Combobox
      label={t("node")}
      value={value}
      options={Object.entries(nodes || {}).map(([key, parts]) => ({
        key,
        label: displayNodeName(parts, key, t),
        name: displayNodeName(parts.slice(-1), key, t),
        detail: displayNodeName(parts.slice(0, -1), "", t),
      }))}
      onSelect={onSelect}
      placeholder={t("jobScopeSearch")}
      icon={
        pending ? <Loader2 size={16} className="spin" /> : <Search size={16} />
      }
      // Nothing chosen yet: the list is what the user came for.
      initiallyOpen={!value}
      empty={t(
        pending
          ? "loading"
          : nodes
            ? "noSearchResults"
            : "jobScopeNeedsVersion",
      )}
      hint={pending ? undefined : t("jobScopeChooseNode")}
    />
  );
}
