import { expect, it } from "vitest";
import { columnOffsets, columnWidths, columnWindow } from "./gridColumns";

// Every character is ten pixels wide, whatever its style.
const measure = (text: string) => text.length * 10;

it("gives each column the width of its header or of its longest value", () => {
  const columns = [
    { name: "id", type: "BIGINT" },
    { name: "a_rather_long_column_name", type: "VARCHAR" },
    { name: "note", type: "VARCHAR" },
  ];
  const rows = [
    { values: [1, "x", "short"] },
    { values: [2, "y", "a value far longer than its column name"] },
    { values: [3, null, "medium text"] },
    { values: [4, "z", "tiny"] },
  ];
  const [id, long, note] = columnWidths(columns, rows, measure);
  // A short column keeps a readable minimum.
  expect(id).toBe(127);
  // The name, the room for its sort arrow, then the padding of a cell.
  expect(long).toBe(250 + 16 + 27);
  expect(note).toBeGreaterThan(390 + 27);
  expect(columnWidths(columns, [], measure)).toEqual([127, 293, 127]);
});

it("finds the columns crossing a span of pixels", () => {
  const offsets = columnOffsets([100, 100, 100, 100, 100]);
  expect(offsets).toEqual([0, 100, 200, 300, 400, 500]);
  expect(columnWindow(offsets, 0, 500)).toEqual([0, 5]);
  expect(columnWindow(offsets, 150, 250)).toEqual([1, 3]);
  // A span that starts on a boundary skips the column before it.
  expect(columnWindow(offsets, 200, 299)).toEqual([2, 3]);
  // Spans outside the table still show its nearest column.
  expect(columnWindow(offsets, -400, -100)).toEqual([0, 1]);
  expect(columnWindow(offsets, 900, 1200)).toEqual([4, 5]);
  expect(columnWindow([0], 0, 100)).toEqual([0, 0]);
});
