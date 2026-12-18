import { FolderSearch } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import GuidedParameter from "./GuidedParameter";
import ColumnPreparation from "./ColumnPreparation";
import { useT } from "./i18n";
import ListInput from "./ListInput";
import { listItemText } from "./listValues";
import { numberBounds } from "./numberBounds";
import ParameterInput from "./ParameterInput";
import { GUIDED_TYPES, PREPARATION_TYPES, typeParts } from "./parameterType";
import Select, { StoredValueOptions } from "./Select";
import SourceFileField from "./SourceFileField";
import type { Column, Json, Parameter, Snapshot } from "./types";
import {
  ExpressionInput,
  ExpressionValues,
  type ExpressionVariables,
} from "./VariableExpression";

export default function ParameterField({
  parameter,
  value,
  onChange,
  onBlur,
  connections,
  location,
  projectFile,
  csv,
  schemas,
  columns,
  inputColumns,
  objects,
  worktree,
  variable,
  expressionVariables,
  onBrowse,
}: {
  parameter: Parameter;
  /** The value set on the node, or else the declared default. */
  value: Json | undefined;
  /** Receives undefined to fall back on the default. */
  onChange: (value: Json | undefined, settings?: Record<string, Json>) => void;
  onBlur?: () => void;
  connections: Snapshot["connections"];
  /**
   * A connection that file or destination parameters resolve against; empty
   * selects project files. It lists file storage connections only.
   */
  location?: boolean;
  projectFile?: boolean;
  csv?: boolean;
  schemas?: string[];
  columns?: Column[];
  inputColumns?: Record<string, Column[]>;
  /** Schema or table names listed from the database connection, for name parameters. */
  objects?: {
    names: string[];
    pending: boolean;
    error: string;
    /** Every name is listed, so the field is a select. */
    complete: boolean;
  };
  worktree?: string;
  /** The variable button shown next to the name, and the bound variable replacing the input. */
  variable?: { control: ReactNode; bound: ReactNode };
  /** The variables an expression can reference; only root flow expressions can. */
  expressionVariables?: ExpressionVariables;
  /** Opens the browser of the connection the field resolves against. */
  onBrowse?: () => void;
}) {
  const t = useT();
  const columnList = useId();
  const objectList = useId();
  const id = useId();
  const name = parameter.name;
  const label = parameter.label || name.replaceAll("_", " ");
  const { type, base, item, options } = typeParts(
    parameter.type ? parameter : "text",
  );
  const text = value == null ? "" : String(value);
  // A choice, keyword or boolean select, which shows only a stored value.
  const choices = base === "boolean" ? ["true", "false"] : options;
  const stored = value == null ? undefined : text;
  // A location lists file storage; other connection parameters reach databases.
  const reachable = connections.filter(
    (c) => (c.family === "storage") === !!location,
  );
  if (base === "secret") return null;
  if (GUIDED_TYPES.includes(base))
    return (
      <GuidedParameter
        type={type}
        label={label}
        description={parameter.description}
        value={value}
        schemas={inputColumns || {}}
        worktree={worktree}
        expressionVariables={expressionVariables}
        onChange={onChange}
        onBlur={onBlur}
      />
    );
  if (PREPARATION_TYPES.includes(base))
    return (
      <ColumnPreparation
        kind={base}
        value={value}
        columns={columns || []}
        onChange={onChange}
        onBlur={onBlur}
      />
    );
  const control = variable?.bound ? (
    variable.bound
  ) : base === "file" && projectFile && worktree ? (
    <SourceFileField
      id={id}
      worktree={worktree}
      value={text}
      onChange={onChange}
      onBlur={onBlur}
      csv={csv}
      expressionVariables={expressionVariables}
    />
  ) : objects?.complete ? (
    <Select
      id={id}
      value={text}
      disabled={objects.pending}
      onChange={(e) => onChange(e.target.value)}
      onBlur={onBlur}
    >
      <option value="">{t("chooseSourceObject")}</option>
      {text && !objects.names.includes(text) && (
        <option value={text}>{text}</option>
      )}
      {objects.names.map((name) => (
        <option key={name}>{name}</option>
      ))}
    </Select>
  ) : choices ? (
    <Select
      id={id}
      value={text}
      onChange={(e) =>
        onChange(
          base === "boolean" ? e.target.value === "true" : e.target.value,
        )
      }
      onBlur={onBlur}
    >
      <StoredValueOptions value={stored} options={choices} />
      {choices.map((x) => (
        <option key={x}>{x}</option>
      ))}
    </Select>
  ) : base === "connection" ? (
    <Select
      id={id}
      value={text}
      onChange={(e) => onChange(e.target.value)}
      onBlur={onBlur}
    >
      {location ? (
        <option value="">{t("projectFiles")}</option>
      ) : (
        !text && <option value="">{t("notConnected")}</option>
      )}
      {text && !reachable.some((c) => c.id === text) && (
        <option value={text} disabled>
          {text} · {t("unavailableConnection")}
        </option>
      )}
      {reachable.map((c) => (
        <option key={c.id} value={c.id}>
          {c.name}
        </option>
      ))}
    </Select>
  ) : base === "list" ? (
    <ListInput
      id={id}
      key={type}
      type={type}
      value={value}
      onChange={onChange}
      onBlur={onBlur}
      suggestions={item === "column" ? schemas : undefined}
    />
  ) : base === "number" ? (
    <ParameterInput
      id={id}
      limits={parameter}
      value={value}
      onChange={onChange}
      onBlur={onBlur}
      commitOnChange
    />
  ) : ["expressions", "expression", "file", "destination"].includes(base) &&
    expressionVariables &&
    (value == null || typeof value !== "object") ? (
    <ExpressionInput
      id={id}
      value={text}
      variables={expressionVariables}
      onChange={onChange}
      onBlur={onBlur}
      singleLine={base === "file" || base === "destination"}
    />
  ) : base === "expressions" && Array.isArray(value) ? (
    <ExpressionLines
      id={id}
      value={value}
      onChange={onChange}
      onBlur={onBlur}
    />
  ) : base === "expressions" || base === "expression" || base === "schema" ? (
    <textarea
      id={id}
      rows={3}
      className="code-input"
      value={typeof value === "object" ? JSON.stringify(value, null, 2) : text}
      onChange={(e) => onChange(e.target.value)}
      onBlur={onBlur}
    />
  ) : (
    <input
      id={id}
      type="text"
      value={text}
      onChange={(e) => onChange(e.target.value)}
      onBlur={onBlur}
      list={
        base === "column" && schemas
          ? columnList
          : objects
            ? objectList
            : undefined
      }
    />
  );
  return (
    <div className="field">
      <span>
        <label htmlFor={id}>
          {location && name === "connection" ? t("location") : label}
        </label>
        {variable?.control}
        <small>
          {parameter.python_type === "int" || parameter.python_type === "float"
            ? parameter.python_type
            : base === "list"
              ? type
              : base}
          {numberBounds(parameter)
            .map((bound) => ` · ${bound}`)
            .join("")}
        </small>
      </span>
      {onBrowse && !variable?.bound ? (
        <div className="browse-field">
          {control}
          <button
            type="button"
            className="button secondary small"
            onClick={onBrowse}
          >
            <FolderSearch size={13} aria-hidden="true" />
            {t("browse")}
          </button>
        </div>
      ) : (
        control
      )}
      {objects && !variable?.bound && (
        <>
          {!objects.complete && (
            <datalist id={objectList}>
              {objects.names.map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
          )}
          {objects.pending ? (
            <small className="muted">{t("listingDatabaseObjects")}</small>
          ) : (
            objects.error && (
              <small className="muted">
                {t("databaseObjectsError").replace("{error}", objects.error)}
              </small>
            )
          )}
        </>
      )}
      {["expressions", "expression", "file", "destination"].includes(base) &&
        expressionVariables && (
          <ExpressionValues value={text} variables={expressionVariables} />
        )}
      {parameter.description && (
        <small className="muted">{parameter.description}</small>
      )}
      {base === "column" && schemas && (
        <datalist id={columnList}>
          {schemas.map((s) => (
            <option key={s} value={s} />
          ))}
        </datalist>
      )}
    </div>
  );
}

/**
 * The expressions of the text: one per line, or separated by blank lines when
 * one of them spans several lines.
 */
const expressionItems = (text: string, blank: boolean) =>
  text
    .split(blank ? /\r?\n[^\S\n]*\r?\n/ : /\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);

/**
 * A list of expressions edited one per line, stored as its nonempty lines.
 * An expression written over several lines keeps them, and blank lines then
 * separate the expressions. The text keeps what is being typed, such as a new
 * empty line.
 */
function ExpressionLines({
  id,
  value,
  onChange,
  onBlur,
}: {
  id: string;
  value: Json[];
  onChange: (value: Json) => void;
  onBlur?: () => void;
}) {
  const items = value.map(listItemText);
  const multiline = items.some((item) => item.includes("\n"));
  const shown = items.join(multiline ? "\n\n" : "\n");
  const [edit, setEdit] = useState({ text: shown, blank: multiline });
  // Another change of the value, such as an undo, replaces the text.
  if (
    expressionItems(edit.text, edit.blank).join("\0") !==
    expressionItems(shown, multiline).join("\0")
  )
    setEdit({ text: shown, blank: multiline });
  return (
    <textarea
      id={id}
      rows={3}
      className="code-input"
      value={edit.text}
      onChange={(e) => {
        setEdit({ ...edit, text: e.target.value });
        onChange(expressionItems(e.target.value, edit.blank));
      }}
      onBlur={onBlur}
    />
  );
}
