// @vitest-environment happy-dom
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import ColumnSelect from "./ColumnSelect";
import Combobox from "./Combobox";

afterEach(cleanup);

const columns = Array.from({ length: 320 }, (_, index) => ({
  name: `sensor_${String(index + 1).padStart(3, "0")}`,
  type: index % 2 ? "DOUBLE" : "INTEGER",
}));
const listed = () =>
  screen.getAllByRole("option").map((option) => option.title);

function Picker({ saved = "" }: { saved?: string }) {
  const [value, setValue] = useState(saved);
  return (
    <>
      <ColumnSelect
        label="Column"
        value={value}
        columns={columns}
        onChange={setValue}
      />
      <output>{value}</output>
    </>
  );
}

it("lists the first columns of a wide schema and says how many it holds back", () => {
  render(<Picker />);
  const field = screen.getByRole("combobox", { name: "Column" });
  expect(field.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("listbox")).toBeNull();
  fireEvent.click(field);
  expect(field.getAttribute("aria-expanded")).toBe("true");
  expect(listed()).toHaveLength(100);
  expect(screen.getByText("220 more: type to narrow the list")).toBeTruthy();
});

it("reaches any column by typing words of its name, then Enter", () => {
  render(<Picker saved="sensor_002" />);
  const field = screen.getByRole<HTMLInputElement>("combobox", {
    name: "Column",
  });
  // The closed field shows the choice and its type.
  expect(field.value).toBe("sensor_002");
  expect(screen.getByText("DOUBLE")).toBeTruthy();
  fireEvent.change(field, { target: { value: "SENSOR 31" } });
  expect(listed()).toEqual([
    "sensor_031",
    "sensor_131",
    "sensor_231",
    "sensor_310",
    "sensor_311",
    "sensor_312",
    "sensor_313",
    "sensor_314",
    "sensor_315",
    "sensor_316",
    "sensor_317",
    "sensor_318",
    "sensor_319",
  ]);
  fireEvent.keyDown(field, { key: "ArrowDown" });
  fireEvent.keyDown(field, { key: "ArrowDown" });
  expect(field.getAttribute("aria-activedescendant")).toBe(
    screen.getAllByRole("option")[2].id,
  );
  fireEvent.keyDown(field, { key: "Enter" });
  expect(screen.getByRole("status").textContent).toBe("sensor_231");
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(field.value).toBe("sensor_231");
});

it("keeps the choice when the list closes without one", () => {
  render(<Picker saved="sensor_002" />);
  const field = screen.getByRole<HTMLInputElement>("combobox", {
    name: "Column",
  });
  fireEvent.change(field, { target: { value: "nothing like it" } });
  expect(screen.getByText("No matching results")).toBeTruthy();
  fireEvent.keyDown(field, { key: "Enter" });
  fireEvent.keyDown(field, { key: "Escape" });
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(field.value).toBe("sensor_002");
  expect(screen.getByRole("status").textContent).toBe("sensor_002");
});

it("starts the arrows from the current choice and marks it", () => {
  render(<Picker saved="sensor_004" />);
  const field = screen.getByRole("combobox", { name: "Column" });
  fireEvent.keyDown(field, { key: "ArrowDown" });
  const options = screen.getAllByRole("option");
  expect(options[3].getAttribute("aria-selected")).toBe("true");
  expect(field.getAttribute("aria-activedescendant")).toBe(options[3].id);
  fireEvent.keyDown(field, { key: "ArrowUp" });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(screen.getByRole("status").textContent).toBe("sensor_003");
});

it("keeps a saved column the input no longer has, and lists leading choices first", () => {
  const change = vi.fn();
  render(
    <ColumnSelect
      label="Column"
      value="removed_column"
      columns={columns.slice(0, 2)}
      onChange={change}
      leading={[{ key: "*", label: "All rows" }]}
    />,
  );
  const field = screen.getByRole<HTMLInputElement>("combobox", {
    name: "Column",
  });
  expect(field.value).toBe("removed_column");
  fireEvent.click(field);
  expect(listed()).toEqual(["removed_column", "*", "sensor_001", "sensor_002"]);
  fireEvent.click(screen.getByRole("option", { name: "All rows" }));
  expect(change).toHaveBeenCalledWith("*");
});

it("shows a hint until something is chosen, and nothing for an unknown value", () => {
  const { rerender } = render(
    <Combobox
      label="Node"
      value=""
      options={[{ key: "a", label: "Flow / Orders", name: "Orders" }]}
      onSelect={() => {}}
      placeholder="Search a node"
      hint="Choose the node to run"
    />,
  );
  const field = screen.getByRole<HTMLInputElement>("combobox", {
    name: "Node",
  });
  expect(screen.getByText("Choose the node to run")).toBeTruthy();
  expect(field.placeholder).toBe("Search a node");
  rerender(
    <Combobox
      label="Node"
      value="gone"
      options={[{ key: "a", label: "Flow / Orders", name: "Orders" }]}
      onSelect={() => {}}
      placeholder="Search a node"
      hint="Choose the node to run"
    />,
  );
  expect(field.value).toBe("");
  expect(screen.queryByText("Choose the node to run")).toBeNull();
  // The list names a choice by its short name, and searches its whole label.
  fireEvent.change(field, { target: { value: "flow" } });
  expect(screen.getByRole("option", { name: "Orders" })).toBeTruthy();
});
