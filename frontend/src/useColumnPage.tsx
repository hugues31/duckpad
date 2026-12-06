import { useState } from "react";
import { countLabel, useT } from "./i18n";
import Pager from "./Pager";

export const COLUMNS_PER_PAGE = 20;

/** Keep original positions so a filtered header still addresses the right cell. */
export function useColumnPage<T extends { name: string }>(
  columns: readonly T[],
  {
    all = false,
    initialColumn,
  }: { all?: boolean; initialColumn?: string } = {},
) {
  const t = useT();
  const [query, setQuery] = useState("");
  const [start, setStart] = useState(() => {
    const index = columns.findIndex((column) => column.name === initialColumn);
    return Math.floor(Math.max(0, index) / COLUMNS_PER_PAGE) * COLUMNS_PER_PAGE;
  });
  const paged = !all && columns.length > COLUMNS_PER_PAGE;
  const needle = paged ? query.trim().toLowerCase() : "";
  const indexed = columns.map((column, index) => ({ column, index }));
  const matches = needle
    ? indexed.filter(({ column }) => column.name.toLowerCase().includes(needle))
    : indexed;
  const last = Math.floor(Math.max(0, matches.length - 1) / COLUMNS_PER_PAGE);
  const offset = Math.min(start, last * COLUMNS_PER_PAGE);
  return {
    items: paged ? matches.slice(offset, offset + COLUMNS_PER_PAGE) : matches,
    controls: paged && (
      <div
        className="column-page"
        role="group"
        aria-label={t("results_columns")}
      >
        <input
          type="search"
          aria-label={t("filterColumnNames")}
          placeholder={t("filterColumnNames")}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setStart(0);
          }}
        />
        <Pager
          offset={offset}
          total={matches.length}
          pageSize={COLUMNS_PER_PAGE}
          onOffset={setStart}
          count={countLabel(t, matches.length, "logColumnsOne", "logColumns")}
        />
      </div>
    ),
  };
}
