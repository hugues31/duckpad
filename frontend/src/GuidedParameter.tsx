import { useId, useState } from "react";
import { api, send } from "./api";
import ColumnChecklist from "./ColumnChecklist";
import ColumnSelect from "./ColumnSelect";
import { useT } from "./i18n";
import { typeParts } from "./parameterType";
import Select, { StoredValueOptions } from "./Select";
import type { Column, Json } from "./types";
import {
  ExpressionInput,
  ExpressionValues,
  type ExpressionVariables,
} from "./VariableExpression";
import {
  expressionReference,
  formatVariableValue,
  usableInExpressions,
} from "./variables";

type Row = Record<string, Json>;
const OPERATORS = [
  "=",
  "!=",
  ">",
  ">=",
  "<",
  "<=",
  "LIKE",
  "IS NULL",
  "IS NOT NULL",
];
const FUNCTIONS = ["COUNT", "COUNT DISTINCT", "SUM", "AVG", "MIN", "MAX"];
const numeric =
  /^(U?(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|BIGNUM|FLOAT|DOUBLE|DECIMAL\b)/i;
const initial = (kind: string): Json =>
  kind === "conditions"
    ? { mode: "and", conditions: [] }
    : kind === "joined_columns"
      ? "all"
      : [];
/** The variable a condition value references as a whole, else "". */
const referenced = (value: Json | undefined) =>
  /^\{\{\s*var\.(\w+)\s*\}\}$/.exec(String(value ?? "").trim())?.[1] || "";
const record = (value: Json): value is Row =>
  !!value && typeof value === "object" && !Array.isArray(value);
/** A setting as its select shows it: the server's default when missing. */
const setting = (value: Json | undefined, missing: string) =>
  value === undefined ? missing : String(value);
/** A select of settings, which shows only a stored value; see StoredValueOptions. */
function SettingSelect({
  value,
  options,
  onChange,
  ...props
}: {
  value: string | undefined;
  /** Each option's value and label. */
  options: [string, string][];
  onChange: (value: string) => void;
  "aria-label"?: string;
}) {
  return (
    <Select
      {...props}
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value)}
    >
      <StoredValueOptions
        value={value}
        options={options.map(([option]) => option)}
      />
      {options.map(([option, label]) => (
        <option key={option} value={option}>
          {label}
        </option>
      ))}
    </Select>
  );
}

/** Forms belong to public parameter types, including on user-authored templates. */
export default function GuidedParameter({
  type,
  label,
  description,
  value,
  schemas,
  worktree,
  expressionVariables,
  onChange,
  onBlur,
}: {
  type: string;
  /** The parameter's label, or its name. */
  label: string;
  description?: string;
  value: Json | undefined;
  schemas: Record<string, Column[]>;
  worktree?: string;
  expressionVariables?: ExpressionVariables;
  onChange: (value: Json) => void;
  onBlur?: () => void;
}) {
  const t = useT();
  const sqlId = useId();
  const { base: kind, ports = [] } = typeParts(type);
  const columns = schemas[ports[0]] || [];
  const current = value ?? initial(kind);
  const advanced =
    typeof current === "string" &&
    !(kind === "joined_columns" && ["all", "left"].includes(current));
  const [error, setError] = useState("");
  // Only root flow nodes receive variables; a condition value can reference one.
  const usable = Object.entries(
    expressionVariables?.summary?.declarations || {},
  ).filter(([, declared]) => usableInExpressions(declared.type));
  const [pending, setPending] = useState(false);
  const choose = (
    label: string,
    selected: Json | undefined,
    change: (v: string) => void,
    choices = columns,
    all = false,
  ) => (
    <div className="field">
      <span>{label}</span>
      <ColumnSelect
        label={label}
        value={String(selected ?? "")}
        columns={choices}
        onChange={change}
        leading={all ? [{ key: "*", label: t("allRows") }] : undefined}
      />
    </div>
  );
  const condition = (
    data: Json,
    change: (v: Json) => void,
    depth = 0,
  ): React.ReactNode => {
    if (!record(data)) return <p role="alert">{t("invalidGuidedSettings")}</p>;
    if (Array.isArray(data.conditions)) {
      const children = data.conditions;
      const update = (i: number, v: Json) =>
        change({
          ...data,
          conditions: children.map((c, n) => (n === i ? v : c)),
        });
      return (
        <fieldset className="preparation-row">
          <legend>{t("conditionGroup")}</legend>
          <SettingSelect
            aria-label={t("matchConditions")}
            value={setting(data.mode, "and")}
            options={[
              ["and", t("allConditions")],
              ["or", t("anyCondition")],
            ]}
            onChange={(mode) => change({ ...data, mode })}
          />
          {children.map((c, i) => (
            <div key={i}>
              {condition(c, (v) => update(i, v), depth + 1)}
              <button
                type="button"
                className="text-button danger"
                onClick={() =>
                  change({
                    ...data,
                    conditions: children.filter((_, n) => n !== i),
                  })
                }
              >
                {t("remove")}
              </button>
            </div>
          ))}
          <div className="preparation-actions">
            <button
              type="button"
              className="text-button"
              onClick={() =>
                change({
                  ...data,
                  conditions: [
                    ...children,
                    {
                      column: columns[0]?.name || "",
                      operator: "=",
                      value: "",
                    },
                  ],
                })
              }
            >
              {t("addCondition")}
            </button>
            {depth < 5 && (
              <button
                type="button"
                className="text-button"
                onClick={() =>
                  change({
                    ...data,
                    conditions: [...children, { mode: "or", conditions: [] }],
                  })
                }
              >
                {t("addConditionGroup")}
              </button>
            )}
          </div>
        </fieldset>
      );
    }
    const type = columns.find((c) => c.name === data.column)?.type || "";
    const variable = referenced(data.value);
    return (
      <div className="measure-form">
        {choose(t("column"), data.column, (column) =>
          change({ ...data, column }),
        )}
        <label className="field">
          <span>{t("operator")}</span>
          <Select
            aria-label={t("operator")}
            value={setting(data.operator, "=")}
            onChange={(e) => change({ ...data, operator: e.target.value })}
          >
            <StoredValueOptions
              value={setting(data.operator, "=")}
              options={OPERATORS}
            />
            {OPERATORS.map((op) => (
              <option
                key={op}
                disabled={op === "LIKE" && !!type && type !== "VARCHAR"}
              >
                {op}
              </option>
            ))}
          </Select>
        </label>
        {!String(data.operator).includes("NULL") && (
          <div className="field">
            <span>{t("value")}</span>
            <div className="filter-value">
              {(!!usable.length || !!variable) && (
                <Select
                  aria-label={t("filterValueSource")}
                  value={variable}
                  onChange={(e) =>
                    change({
                      ...data,
                      value: e.target.value
                        ? expressionReference(e.target.value)
                        : "",
                    })
                  }
                >
                  <option value="">{t("fixedValue")}</option>
                  <optgroup label={t("variables")}>
                    {variable && !usable.some(([n]) => n === variable) && (
                      <option value={variable}>{variable}</option>
                    )}
                    {usable.map(([name, declared]) => {
                      const shown =
                        declared.values[expressionVariables?.environment || ""];
                      return (
                        <option key={name} value={name}>
                          {name} ·{" "}
                          {shown?.error
                            ? t("noVariableValue")
                            : formatVariableValue(shown?.value)}
                        </option>
                      );
                    })}
                  </optgroup>
                </Select>
              )}
              {!variable && (
                <input
                  aria-label={t("value")}
                  value={String(data.value ?? "")}
                  onChange={(e) => change({ ...data, value: e.target.value })}
                />
              )}
            </div>
          </div>
        )}
      </div>
    );
  };
  const settingRows = Array.isArray(current) ? current : [];
  const update = (i: number, patch: Row) =>
    onChange(
      settingRows.map((row, n) =>
        n === i && record(row) ? { ...row, ...patch } : row,
      ),
    );
  // Pre-select a key only when both inputs share its name: the first column of
  // each side would be a valid but usually wrong join.
  const shared = columns.find((c) =>
    (schemas[ports[1]] || []).some((r) => r.name === c.name),
  )?.name;
  const newRow = (): Row =>
    kind === "join_keys"
      ? { left: shared || "", right: shared || "" }
      : kind === "ordering"
        ? { column: columns[0]?.name || "", direction: "asc", nulls: "last" }
        : {
            function: "COUNT",
            column: "*",
            alias: `count_${settingRows.length + 1}`,
          };
  return (
    <section
      className="query-builder column-preparation"
      aria-label={label}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) onBlur?.();
      }}
    >
      <h4>{label}</h4>
      {description && <p className="muted small">{description}</p>}
      {!columns.length && <p className="muted small">{t("schemaHint")}</p>}
      {kind === "joined_columns" && (
        <p className="muted small">{t("joinColumnsHint")}</p>
      )}
      {kind === "join_keys" && (
        <p className="muted small">{t("joinRowsHint")}</p>
      )}
      {kind === "conditions" && !advanced && (
        <p className="muted small">{t("emptyConditionsHint")}</p>
      )}
      {advanced ? (
        <div className="field">
          <label htmlFor={sqlId}>
            {label} · {t("advancedSql")}
          </label>
          {expressionVariables ? (
            <>
              <ExpressionInput
                id={sqlId}
                value={current as string}
                variables={expressionVariables}
                onChange={onChange}
                onBlur={onBlur}
              />
              <ExpressionValues
                value={current as string}
                variables={expressionVariables}
              />
            </>
          ) : (
            <textarea
              id={sqlId}
              className="code-input"
              value={current as string}
              onChange={(e) => onChange(e.target.value)}
            />
          )}
        </div>
      ) : kind === "conditions" ? (
        condition(current, onChange)
      ) : kind === "joined_columns" ? (
        <SettingSelect
          aria-label={t("joinOutputColumns")}
          value={value === undefined ? undefined : String(current)}
          options={[
            ["all", t("bothInputs")],
            ["left", t("leftInputOnly")],
          ]}
          onChange={onChange}
        />
      ) : kind === "columns" || kind === "group_columns" ? (
        <>
          <ColumnChecklist
            legend={t(kind === "group_columns" ? "groupBy" : "columns")}
            columns={columns}
            value={settingRows.map(String)}
            onChange={onChange}
          />
          {kind === "group_columns" && (
            <p className="muted small">{t("noGroupsHint")}</p>
          )}
        </>
      ) : (
        <>
          {settingRows.map((row, i) =>
            !record(row) ? (
              <p role="alert" key={i}>
                {t("invalidGuidedSettings")}
              </p>
            ) : (
              <fieldset className="preparation-row" key={i}>
                <legend>{i + 1}</legend>
                {kind === "join_keys" ? (
                  <>
                    {choose(t("leftKey"), row.left, (left) =>
                      update(i, { left }),
                    )}
                    {choose(
                      t("rightKey"),
                      row.right,
                      (right) => update(i, { right }),
                      schemas[ports[1]] || [],
                    )}
                  </>
                ) : kind === "ordering" ? (
                  <>
                    {choose(t("column"), row.column, (column) =>
                      update(i, { column }),
                    )}
                    <label className="field">
                      <span>{t("sortDirection")}</span>
                      <SettingSelect
                        value={setting(row.direction, "asc")}
                        options={[
                          ["asc", "ASC"],
                          ["desc", "DESC"],
                        ]}
                        onChange={(direction) => update(i, { direction })}
                      />
                    </label>
                    <label className="field">
                      <span>{t("nullPlacement")}</span>
                      <SettingSelect
                        value={setting(row.nulls, "last")}
                        options={[
                          ["first", t("nullsFirst")],
                          ["last", t("nullsLast")],
                        ]}
                        onChange={(nulls) => update(i, { nulls })}
                      />
                    </label>
                  </>
                ) : (
                  <>
                    <label className="field">
                      <span>{t("function")}</span>
                      <SettingSelect
                        value={setting(row.function, "COUNT")}
                        options={FUNCTIONS.map((fn) => [fn, fn])}
                        onChange={(fn) =>
                          update(i, {
                            function: fn,
                            column: fn === "COUNT" ? "*" : "",
                          })
                        }
                      />
                    </label>
                    {choose(
                      t("column"),
                      row.column,
                      (column) => update(i, { column }),
                      ["SUM", "AVG"].includes(String(row.function))
                        ? columns.filter((c) => numeric.test(c.type))
                        : columns,
                      row.function === "COUNT",
                    )}
                    <label className="field">
                      <span>{t("alias")}</span>
                      <input
                        value={String(row.alias || "")}
                        onChange={(e) => update(i, { alias: e.target.value })}
                      />
                    </label>
                  </>
                )}
                <button
                  type="button"
                  className="text-button danger"
                  onClick={() =>
                    onChange(settingRows.filter((_, n) => n !== i))
                  }
                >
                  {t("remove")}
                </button>
              </fieldset>
            ),
          )}
          <button
            type="button"
            className="text-button"
            onClick={() => onChange([...settingRows, newRow()])}
          >
            {t(
              kind === "join_keys"
                ? "addKeyPair"
                : kind === "ordering"
                  ? "addSortColumn"
                  : "addMeasure",
            )}
          </button>
        </>
      )}
      {error && (
        <p className="notice error" role="alert">
          {error}
        </p>
      )}
      <div className="preparation-actions">
        <button
          type="button"
          className="text-button"
          disabled={pending || (!advanced && !worktree)}
          onClick={async () => {
            setError("");
            if (advanced) {
              onChange(initial(kind));
              return;
            }
            if (Array.isArray(current) && current.length === 0) {
              onChange("");
              return;
            }
            setPending(true);
            try {
              const result = await api<{ sql: string }>(
                `/worktrees/${worktree}/parameter-sql`,
                send({ type, value: current, schemas }),
              );
              onChange(result.sql);
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setPending(false);
            }
          }}
        >
          {t(advanced ? "resetGuidedForm" : "advancedSql")}
        </button>
      </div>
    </section>
  );
}
