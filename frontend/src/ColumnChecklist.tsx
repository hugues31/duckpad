import { useState } from "react";
import { ColumnFilter, useColumnFilter } from "./columnFilter";
import { useT, type TranslationKey } from "./i18n";
import type { Column } from "./types";

/**
 * The columns of an input to tick, in schema order. A wide schema is narrowed
 * by name, to the selection, and ticked or cleared as shown.
 */
export default function ColumnChecklist({
  legend,
  columns,
  value,
  onChange,
}: {
  legend: string;
  columns: readonly Column[];
  value: string[];
  onChange: (value: string[]) => void;
}) {
  const t = useT();
  const [selectedOnly, setSelectedOnly] = useState(false);
  // A saved name the input lacks stays visible to uncheck.
  const listed = [
    ...columns,
    ...value
      .filter((name) => !columns.some((column) => column.name === name))
      .map((name) => ({ name, type: "" })),
  ];
  const filter = useColumnFilter(listed);
  const only = selectedOnly && filter.wide && value.length > 0;
  const shown = filter.items
    .map(({ column }) => column)
    .filter((column) => !only || value.includes(column.name));
  const unchecked = shown.filter((column) => !value.includes(column.name));
  const count = (key: TranslationKey, items: unknown[]) =>
    t(key).replace("{count}", items.length.toLocaleString());
  return (
    <fieldset className="column-choices">
      <legend>{legend}</legend>
      <ColumnFilter filter={filter} />
      <div className="column-choices-list">
        {shown.map((column) => (
          <label className="preparation-toggle" key={column.name}>
            <input
              type="checkbox"
              checked={value.includes(column.name)}
              onChange={(event) =>
                onChange(
                  event.target.checked
                    ? [...value, column.name]
                    : value.filter((name) => name !== column.name),
                )
              }
            />
            {column.name}
            {column.type && <small className="muted">{column.type}</small>}
          </label>
        ))}
        {!shown.length && !!listed.length && (
          <p className="muted small">{t("noColumnMatches")}</p>
        )}
      </div>
      {filter.wide && (
        <div className="preparation-actions">
          {(only || value.length > 0) && (
            <button
              type="button"
              className="text-button"
              aria-pressed={only}
              onClick={() => setSelectedOnly(!only)}
            >
              {only ? t("showAllColumns") : count("showSelectedColumns", value)}
            </button>
          )}
          {!!filter.query.trim() &&
            (unchecked.length ? (
              <button
                type="button"
                className="text-button"
                onClick={() =>
                  onChange([...value, ...unchecked.map(({ name }) => name)])
                }
              >
                {count("selectShownColumns", unchecked)}
              </button>
            ) : (
              !!shown.length && (
                <button
                  type="button"
                  className="text-button"
                  onClick={() =>
                    onChange(
                      value.filter(
                        (name) => !shown.some((column) => column.name === name),
                      ),
                    )
                  }
                >
                  {count("clearShownColumns", shown)}
                </button>
              )
            ))}
        </div>
      )}
    </fieldset>
  );
}
