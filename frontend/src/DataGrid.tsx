import {
  memo,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { formatValue } from "./graph";
import {
  columnOffsets,
  columnWidths,
  columnWindow,
  WINDOWED_COLUMNS,
} from "./gridColumns";
import type { Column, Json } from "./types";

type Row = { id: number; values: Json[] };
type RenderCell = (value: Json, column: Column, row: Row) => ReactNode;

// Columns exist this far beyond the view, which follows scrolling by steps.
const MARGIN = 480;
const STEP = 240;
type View = { left: number; width: number };
const viewOf = (element: HTMLElement, current: View): View =>
  Math.abs(element.scrollLeft - current.left) < STEP &&
  element.clientWidth === current.width
    ? current
    : { left: element.scrollLeft, width: element.clientWidth };

/** Scrolling a wide table renders only the cells of the columns entering the view. */
const GridCell = memo(function GridCell({
  value,
  column,
  row,
  position,
  cell,
}: {
  value: Json;
  column: Column;
  row: Row;
  /** The column's rank among all of them, when only some exist. */
  position?: number;
  cell?: RenderCell;
}) {
  return (
    <td aria-colindex={position}>
      {cell ? (
        cell(value, column, row)
      ) : (
        <span className={`cell-text ${value === null ? "null" : ""}`}>
          {formatValue(value)}
        </span>
      )}
    </td>
  );
});

/**
 * Tabular rows with optional interactive headers and cells. A wide table gives
 * every column the width its header and values need, then lays out only the
 * columns in view: hundreds of columns scroll like a few.
 */
export default function DataGrid({
  columns,
  rows,
  offset = 0,
  reveal,
  choice,
  label,
  header,
  cell,
  children,
}: {
  columns: Column[];
  rows: Row[];
  offset?: number;
  /** A column to bring to the middle of the view and mark. */
  reveal?: string;
  /** Names the reader's choice of columns: another one starts from its first column. */
  choice?: string;
  /** Names a table without buttons, whose scrolling area then takes the keyboard focus. */
  label?: string;
  header?: (column: Column) => ReactNode;
  cell?: RenderCell;
  children?: ReactNode;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const windowed = columns.length > WINDOWED_COLUMNS;
  const offsets = useMemo(
    () => (windowed ? columnOffsets(columnWidths(columns, rows)) : null),
    [windowed, columns, rows],
  );
  const [view, setView] = useState<View>({ left: 0, width: 1600 });
  useEffect(() => {
    const element = scroller.current;
    if (!element || !windowed || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() =>
      setView((current) => viewOf(element, current)),
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [windowed]);
  // The row numbers keep their place while the columns scroll below them.
  const gutter = Math.max(48, String(offset + rows.length).length * 6 + 22);
  const [start, end] = offsets
    ? columnWindow(offsets, view.left - MARGIN, view.left + view.width + MARGIN)
    : [0, columns.length];
  const before = offsets ? offsets[start] : 0;
  const after = offsets ? offsets[columns.length] - offsets[end] : 0;
  const shown = useMemo(() => columns.slice(start, end), [columns, start, end]);

  // Another choice of columns starts from its first one, on the same rows.
  const chosen = useRef(choice);
  useLayoutEffect(() => {
    const element = scroller.current;
    if (chosen.current === choice) return;
    chosen.current = choice;
    if (!element) return;
    element.scrollLeft = 0;
    if (windowed) setView((current) => viewOf(element, current));
  }, [choice, windowed]);

  // The revealed column stays centered while rows load, until the reader scrolls.
  const followed = useRef<string | undefined>(undefined);
  const moving = useRef(false);
  useLayoutEffect(() => {
    followed.current = reveal;
  }, [reveal]);
  useLayoutEffect(() => {
    const element = scroller.current;
    const index = columns.findIndex((column) => column.name === reveal);
    if (!element || index < 0 || followed.current !== reveal) return;
    const heading = element.querySelector<HTMLElement>(
      `th[data-column="${CSS.escape(columns[index].name)}"]`,
    );
    const numbers = element.querySelector<HTMLElement>("th")?.offsetWidth ?? 0;
    const [left, width] = offsets
      ? [gutter + offsets[index], offsets[index + 1] - offsets[index]]
      : [heading?.offsetLeft ?? 0, heading?.offsetWidth ?? 0];
    const target = Math.max(
      0,
      Math.min(
        left - (element.clientWidth + numbers - width) / 2,
        element.scrollWidth - element.clientWidth,
      ),
    );
    if (Math.abs(element.scrollLeft - target) < 1) return;
    moving.current = true;
    element.scrollLeft = target;
    // Without computed widths, the rows decide where a column is.
  }, [reveal, columns, rows, offsets, gutter]);

  const gap = (width: number, heading = false) => {
    const Tag = heading ? "th" : "td";
    return width > 0 && <Tag className="column-gap" aria-hidden="true" />;
  };
  return (
    <div
      className="data-scroll"
      ref={scroller}
      {...(label && { role: "region", "aria-label": label, tabIndex: 0 })}
      onScroll={(event) => {
        const element = event.currentTarget;
        // Only the reader's scrolling releases the revealed column.
        if (moving.current) moving.current = false;
        else followed.current = undefined;
        if (windowed) setView((current) => viewOf(element, current));
      }}
    >
      <table
        className={`data-table${offsets ? " windowed" : ""}`}
        style={
          offsets ? { width: gutter + offsets[columns.length] } : undefined
        }
        aria-colcount={offsets ? columns.length + 1 : undefined}
      >
        {offsets && (
          <colgroup>
            <col style={{ width: gutter }} />
            {before > 0 && <col style={{ width: before }} />}
            {shown.map((column, index) => (
              <col
                key={column.name}
                style={{
                  width: offsets[start + index + 1] - offsets[start + index],
                }}
              />
            ))}
            {after > 0 && <col style={{ width: after }} />}
          </colgroup>
        )}
        <thead>
          <tr>
            <th className="row-number">#</th>
            {gap(before, true)}
            {shown.map((column, index) => (
              <th
                key={column.name}
                className={column.name === reveal ? "revealed" : undefined}
                data-column={column.name}
                aria-colindex={offsets ? start + index + 2 : undefined}
              >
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
            {gap(after, true)}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={row.id}>
              <td className="row-number">{offset + index + 1}</td>
              {gap(before)}
              {shown.map((column, index) => (
                <GridCell
                  key={column.name}
                  value={row.values[start + index]}
                  column={column}
                  row={row}
                  position={offsets ? start + index + 2 : undefined}
                  cell={cell}
                />
              ))}
              {gap(after)}
            </tr>
          ))}
        </tbody>
      </table>
      {children}
    </div>
  );
}
