import { Columns3, X } from "lucide-react";
import { useMemo, useState } from "react";
import { useT } from "./i18n";

/** A schema with more columns than this is searched by name rather than read. */
export const WIDE_SCHEMA = 20;
/** A schema with more columns than this opens on demand in a document. */
export const FOLDED_SCHEMA = 50;

/** The columns whose name contains every word of the query, with their position. */
export function matchColumns<T extends { name: string }>(
  columns: readonly T[],
  query: string,
) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const indexed = columns.map((column, index) => ({ column, index }));
  return words.length
    ? indexed.filter(({ column }) => {
        const name = column.name.toLowerCase();
        return words.every((word) => name.includes(word));
      })
    : indexed;
}

/** The columns a reader narrowed a wide schema to; every column of a short one. */
export function useColumnFilter<T extends { name: string }>(
  columns: readonly T[],
) {
  const [query, setQuery] = useState("");
  const wide = columns.length > WIDE_SCHEMA;
  const items = useMemo(
    () => matchColumns(columns, wide ? query : ""),
    [columns, wide, query],
  );
  return { items, wide, query, setQuery, total: columns.length };
}

/** The name filter of a wide schema, with the number of columns it keeps. */
export function ColumnFilter({
  filter,
}: {
  filter: ReturnType<typeof useColumnFilter>;
}) {
  const t = useT();
  if (!filter.wide) return null;
  return (
    <div className="search column-filter">
      <Columns3 size={13} aria-hidden="true" />
      <input
        aria-label={t("filterColumnNames")}
        placeholder={t("filterColumnNames")}
        value={filter.query}
        onChange={(event) => filter.setQuery(event.target.value)}
      />
      {filter.query && (
        <>
          <span className="column-filter-count" aria-live="polite">
            {filter.items.length} / {filter.total}
          </span>
          <button
            type="button"
            className="icon"
            title={t("clear")}
            aria-label={t("clear")}
            onClick={() => filter.setQuery("")}
          >
            <X size={12} />
          </button>
        </>
      )}
    </div>
  );
}
