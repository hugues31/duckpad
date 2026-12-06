import type { ReactNode } from "react";
import { useColumnPage } from "./useColumnPage";
import { formatValue } from "./graph";
import type { Column, Json } from "./types";

/** Shared row numbering and table structure; callers own sorting and cell actions. */
export default function DataGrid({
  columns,
  rows,
  offset = 0,
  initialColumn,
  header,
  cell,
  children,
}: {
  columns: Column[];
  rows: { id: number; values: Json[] }[];
  offset?: number;
  initialColumn?: string;
  header?: (column: Column) => ReactNode;
  cell?: (
    value: Json,
    column: Column,
    row: { id: number; values: Json[] },
  ) => ReactNode;
  children?: ReactNode;
}) {
  const { items, controls } = useColumnPage(columns, { initialColumn });
  return (
    <>
      {controls}
      <div className="data-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th className="row-number">#</th>
              {items.map(({ column }) => (
                <th key={column.name} data-column={column.name}>
                  {header ? (
                    header(column)
                  ) : (
                    <span className="column-heading">
                      <span>{column.name}</span>
                      <small>{column.type}</small>
                    </span>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={row.id}>
                <td className="row-number">{offset + index + 1}</td>
                {items.map(({ column, index }) => {
                  const value = row.values[index];
                  return (
                    <td key={column.name}>
                      {cell ? (
                        cell(value, column, row)
                      ) : (
                        <span
                          className={`cell-text ${value === null ? "null" : ""}`}
                        >
                          {formatValue(value)}
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        {children}
      </div>
    </>
  );
}
