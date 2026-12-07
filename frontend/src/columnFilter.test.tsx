// @vitest-environment happy-dom
import { afterEach, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ColumnFilter, matchColumns, useColumnFilter } from "./columnFilter";

afterEach(cleanup);

const named = (count: number) =>
  Array.from({ length: count }, (_, index) => ({
    name: `sensor_${String(index + 1).padStart(3, "0")}_bar`,
  }));

function Schema({ count }: { count: number }) {
  const filter = useColumnFilter(named(count));
  return (
    <>
      <ColumnFilter filter={filter} />
      <output>{filter.items.map(({ index }) => index).join(",")}</output>
    </>
  );
}

it("matches every word of a query anywhere in a name, keeping positions", () => {
  const columns = [
    { name: "energy_001_kwh" },
    { name: "Pressure_001_bar" },
    { name: "pressure_010_bar" },
  ];
  expect(matchColumns(columns, "  ")).toHaveLength(3);
  expect(matchColumns(columns, "PRESS 010").map(({ index }) => index)).toEqual([
    2,
  ]);
  expect(matchColumns(columns, "001").map(({ column }) => column.name)).toEqual(
    ["energy_001_kwh", "Pressure_001_bar"],
  );
  expect(matchColumns(columns, "volume")).toEqual([]);
});

it("leaves a short schema without a filter", () => {
  render(<Schema count={20} />);
  expect(screen.queryByLabelText("Filter column names")).toBeNull();
  expect(screen.getByRole("status").textContent?.split(",")).toHaveLength(20);
});

it("narrows a wide schema, counts what remains and clears", () => {
  render(<Schema count={120} />);
  const field = screen.getByLabelText("Filter column names");
  fireEvent.change(field, { target: { value: "sensor 11" } });
  // sensor_011, then sensor_110 to sensor_119.
  expect(screen.getByRole("status").textContent).toBe(
    "10,109,110,111,112,113,114,115,116,117,118",
  );
  expect(screen.getByText("11 / 120")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByRole("status").textContent?.split(",")).toHaveLength(120);
  expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
});
