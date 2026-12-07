import { formatValue } from "./graph";
import type { Column, Json } from "./types";

/** With more columns than this, a grid lays out only the columns in view. */
export const WINDOWED_COLUMNS = 50;

/** The text styles of a grid: values, column names and column types. */
export type GridFont = "cell" | "name" | "type";
export type Measure = (text: string, font: GridFont) => number;

// The horizontal padding and border of a cell, and the width its header keeps.
const CELL_CHROME = 27;
const MIN_CONTENT = 100;
// Room for the sort arrow a header shows after its name.
const SORT_MARK = 16;
// A proportional font can make a text wider than a longer one.
const SLACK = 1.04;

const fonts: Record<GridFont, string> = {
  cell: "12px",
  name: "550 12px",
  type: "10px",
};
let context: CanvasRenderingContext2D | null | undefined;
let family = "";

/** The width of a text as the grid draws it; an estimate where no canvas exists. */
export const measureText: Measure = (text, font) => {
  if (context === undefined) {
    context = document.createElement("canvas").getContext?.("2d") ?? null;
    family = getComputedStyle(document.documentElement).fontFamily;
  }
  const size = font === "type" ? 10 : 12;
  if (!context) return text.length * size * 0.6;
  context.font = `${fonts[font]} ${family || "sans-serif"}`;
  // Column types are letter-spaced.
  return (
    context.measureText(text).width + (font === "type" ? text.length * 0.3 : 0)
  );
};

/**
 * The width each column needs for its header and the values of these rows, so
 * columns outside the view can be skipped without changing the layout.
 */
export function columnWidths(
  columns: readonly Column[],
  rows: readonly { values: Json[] }[],
  measure: Measure = measureText,
) {
  return columns.map((column, index) => {
    // Only the three longest values are measured.
    const longest: string[] = [];
    for (const row of rows) {
      const text = formatValue(row.values[index]);
      if (longest.includes(text)) continue;
      if (longest.length < 3) longest.push(text);
      else {
        const shortest = longest.reduce(
          (least, kept, i) => (kept.length < longest[least].length ? i : least),
          0,
        );
        if (longest[shortest].length < text.length) longest[shortest] = text;
      }
    }
    const content = Math.max(
      MIN_CONTENT,
      measure(column.name, "name") + SORT_MARK,
      measure(column.type, "type"),
      ...longest.map((text) => measure(text, "cell") * SLACK),
    );
    return Math.ceil(content) + CELL_CHROME;
  });
}

/** The left edge of each column, then the width of them all. */
export function columnOffsets(widths: readonly number[]) {
  const offsets = [0];
  for (const width of widths) offsets.push(offsets[offsets.length - 1] + width);
  return offsets;
}

/** The columns [start, end) that cross the pixels from `left` to `right`. */
export function columnWindow(
  offsets: readonly number[],
  left: number,
  right: number,
): [number, number] {
  const count = offsets.length - 1;
  // The last column that starts at or before a position.
  const at = (position: number) => {
    let low = 0;
    let high = count;
    while (low < high) {
      const middle = (low + high + 1) >> 1;
      if (offsets[middle] <= position) low = middle;
      else high = middle - 1;
    }
    return low;
  };
  const start = Math.min(at(Math.max(0, left)), Math.max(0, count - 1));
  return [start, Math.min(count, Math.max(start, at(right)) + 1)];
}
