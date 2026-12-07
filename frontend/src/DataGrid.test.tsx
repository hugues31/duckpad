// @vitest-environment happy-dom
import { afterEach, expect, it } from "vitest";
import { cleanup, fireEvent, render } from "@testing-library/react";
import DataGrid from "./DataGrid";

afterEach(cleanup);

// Without a canvas, every one of these columns is 127 pixels wide.
const WIDTH = 127;
const table = (count: number, base = 0) => ({
  columns: Array.from({ length: count }, (_, index) => ({
    name: `c${index + 1}`,
    type: "INTEGER",
  })),
  rows: [0, 1].map((id) => ({
    id,
    values: Array.from({ length: count }, (_, index) => base + index + 1),
  })),
});
const headings = (container: HTMLElement) =>
  [...container.querySelectorAll<HTMLElement>("th[data-column]")].map(
    (heading) => heading.dataset.column,
  );
const scrollTo = (scroller: HTMLElement, left: number) => {
  scroller.scrollLeft = left;
  fireEvent.scroll(scroller);
};

it("renders every column of an ordinary table", () => {
  const { container } = render(<DataGrid {...table(50)} offset={100} />);
  expect(headings(container)).toHaveLength(50);
  const grid = container.querySelector("table")!;
  expect(grid.className).toBe("data-table");
  expect(grid.hasAttribute("aria-colcount")).toBe(false);
  expect(container.querySelector(".column-gap")).toBeNull();
  expect(container.querySelector("td.row-number")?.textContent).toBe("101");
});

it("lays out only the columns of a wide table that are in view", () => {
  const { container } = render(<DataGrid {...table(300)} />);
  const scroller = container.querySelector<HTMLElement>(".data-scroll")!;
  const grid = container.querySelector("table")!;
  expect(grid.className).toBe("data-table windowed");
  // The row numbers, then every column: assistive tools know the whole width.
  expect(grid.getAttribute("aria-colcount")).toBe("301");
  expect(grid.style.width).toBe(`${48 + 300 * WIDTH}px`);
  expect(headings(container)).toContain("c1");
  expect(headings(container).length).toBeLessThan(30);

  scrollTo(scroller, 200 * WIDTH);
  const shown = headings(container);
  expect(shown).toContain("c201");
  expect(shown).not.toContain("c1");
  expect(shown).not.toContain("c300");
  expect(shown.length).toBeLessThan(30);
  // Cells stay under their header, and say which column of the table they are.
  const first = Number(shown[0]!.slice(1));
  const row = container.querySelector("tbody tr")!;
  const cells = [...row.querySelectorAll("td:not(.row-number, .column-gap)")];
  expect(cells.map((cell) => cell.textContent)).toEqual(
    shown.map((name) => name!.slice(1)),
  );
  expect(cells[0].getAttribute("aria-colindex")).toBe(String(first + 1));
  expect(
    container
      .querySelector('th[data-column="c201"]')
      ?.getAttribute("aria-colindex"),
  ).toBe("202");
  // One spacer on each side stands for the columns left out.
  expect(row.querySelectorAll("td.column-gap")).toHaveLength(2);
  const widths = [...container.querySelectorAll("col")].map((column) =>
    parseInt(column.style.width),
  );
  expect(widths.reduce((sum, width) => sum + width)).toBe(48 + 300 * WIDTH);

  // A small move keeps the same columns: the view follows by steps.
  scrollTo(scroller, 200 * WIDTH + 100);
  expect(headings(container)).toEqual(shown);
});

it("starts another choice of columns from its first one, on the same rows", () => {
  const { container, rerender } = render(<DataGrid {...table(300)} />);
  const scroller = container.querySelector<HTMLElement>(".data-scroll")!;
  scroller.scrollTop = 400;
  scrollTo(scroller, 200 * WIDTH);
  expect(headings(container)).not.toContain("c1");

  // Fewer columns: the view would otherwise stay past their first ones.
  const kept = table(120);
  rerender(<DataGrid {...kept} choice="c1" />);
  expect(scroller.scrollLeft).toBe(0);
  expect(scroller.scrollTop).toBe(400);
  expect(headings(container)).toContain("c1");

  // New rows for the same choice leave the view where the reader put it.
  scrollTo(scroller, 60 * WIDTH);
  rerender(<DataGrid {...table(120, 1000)} choice="c1" />);
  expect(scroller.scrollLeft).toBe(60 * WIDTH);
});

it("brings a revealed column to the middle until the reader scrolls", () => {
  const data = table(300);
  const { container, rerender } = render(<DataGrid {...data} />);
  const scroller = container.querySelector<HTMLElement>(".data-scroll")!;
  Object.defineProperties(scroller, {
    scrollWidth: { value: 48 + 300 * WIDTH },
    clientWidth: { value: 800 },
  });
  rerender(<DataGrid {...data} reveal="c250" />);
  // The column's left edge, less half of the room left around it.
  expect(scroller.scrollLeft).toBe(48 + 249 * WIDTH - (800 - WIDTH) / 2);
  fireEvent.scroll(scroller);
  expect(container.querySelector('th[data-column="c250"]')?.className).toBe(
    "revealed",
  );

  // Another page of rows keeps the column in place.
  scroller.scrollLeft = 0;
  rerender(<DataGrid {...table(300, 1000)} reveal="c250" />);
  expect(scroller.scrollLeft).toBeGreaterThan(30000);
  fireEvent.scroll(scroller);
  // Once the reader has scrolled away, new rows leave the view alone.
  scrollTo(scroller, 0);
  rerender(<DataGrid {...table(300, 2000)} reveal="c250" />);
  expect(scroller.scrollLeft).toBe(0);
});
