// @vitest-environment happy-dom
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import GuidedParameter from "./GuidedParameter";
import type { Json } from "./types";

afterEach(cleanup);
const schemas = {
  orders: [
    { name: "id", type: "BIGINT" },
    { name: "amount", type: "INTEGER" },
    { name: "status", type: "VARCHAR" },
  ],
  customers: [{ name: "key", type: "BIGINT" }],
};

it("allows SQL entry before columns are available", () => {
  const change = vi.fn();
  render(
    <GuidedParameter
      type="ordering(orders)"
      label="order"
      value={[]}
      schemas={{}}
      worktree="worktree"
      onChange={change}
    />,
  );
  fireEvent.click(screen.getByText("Advanced SQL"));
  expect(change).toHaveBeenCalledWith("");
});

/** The choices of the open list of a searchable field. */
const listed = () =>
  within(screen.getByRole("listbox"))
    .getAllByRole("option")
    .map((option) => option.title);

/** The columns a searchable field offers, read from its list. */
function offered(field: HTMLElement) {
  fireEvent.click(field);
  const names = listed();
  fireEvent.keyDown(field, { key: "Escape" });
  return names;
}

function Form({ type, saved }: { type: string; saved?: Json }) {
  const [value, setValue] = useState(saved);
  return (
    <>
      <GuidedParameter
        type={type}
        label="custom rules"
        value={value}
        schemas={schemas}
        onChange={setValue}
      />
      <output>{JSON.stringify(value)}</output>
    </>
  );
}

it("restores nested conditions from saved parameters and edits them without a template ID", () => {
  render(
    <Form
      type="conditions(orders)"
      saved={{
        mode: "and",
        conditions: [
          {
            mode: "or",
            conditions: [{ column: "status", operator: "=", value: "paid" }],
          },
        ],
      }}
    />,
  );
  expect((screen.getByLabelText("Value") as HTMLInputElement).value).toBe(
    "paid",
  );
  fireEvent.change(screen.getByLabelText("Value"), {
    target: { value: "001" },
  });
  expect(screen.getByRole("status").textContent).toContain('"value":"001"');
  fireEvent.click(screen.getAllByText("Add condition")[1]);
  expect(screen.getAllByRole("combobox", { name: "Column" })).toHaveLength(2);
});

it("shows the join output columns a run uses before a choice is stored", () => {
  render(<Form type="joined_columns(orders,customers)" />);
  const select = screen.getByRole<HTMLSelectElement>("combobox", {
    name: "Output columns",
  });
  expect(select.value).toBe("all");
  expect(Array.from(select.options, (option) => option.text)).toEqual([
    "Both inputs",
    "Left input only",
  ]);
  fireEvent.change(select, { target: { value: "left" } });
  expect(screen.getByRole("status").textContent).toBe('"left"');
});

it("marks a stored setting the form does not offer instead of showing another", () => {
  render(
    <Form
      type="measures(orders)"
      saved={[{ function: "MEDIAN", column: "amount", alias: "middle" }]}
    />,
  );
  const select = screen.getByLabelText<HTMLSelectElement>("Function", {
    selector: "select",
  });
  expect(select.value).toBe("MEDIAN");
  expect(select.selectedOptions[0].text).toBe("MEDIAN · Unavailable");
  expect(select.selectedOptions[0].disabled).toBe(true);
  fireEvent.change(select, { target: { value: "SUM" } });
  expect(screen.getByRole("status").textContent).toContain('"function":"SUM"');
});

it("finds a column by typing a part of its name", () => {
  render(
    <Form
      type="conditions(orders)"
      saved={{ column: "status", operator: "=", value: "paid" }}
    />,
  );
  const column = screen.getByRole("combobox", {
    name: "Column",
  }) as HTMLInputElement;
  expect(column.value).toBe("status");
  fireEvent.change(column, { target: { value: "MOU" } });
  expect(listed()).toEqual(["amount"]);
  fireEvent.keyDown(column, { key: "Enter" });
  expect(column.value).toBe("amount");
  expect(screen.getByRole("status").textContent).toContain('"column":"amount"');
});

it("uses the two declared input ports for any join parameter", () => {
  render(
    <Form
      type="join_keys(orders,customers)"
      saved={[{ left: "id", right: "key" }]}
    />,
  );
  const keys = (name: string) =>
    screen.getAllByRole<HTMLInputElement>("combobox", { name });
  expect(keys("Left key")[0].value).toBe("id");
  expect(keys("Right key")[0].value).toBe("key");
  fireEvent.click(screen.getByText("Add key pair"));
  expect(keys("Left key")).toHaveLength(2);
  expect(offered(keys("Left key")[1])).toEqual(["id", "amount", "status"]);
  expect(offered(keys("Right key")[1])).toEqual(["key"]);
});

it("offers numeric columns for SUM and preserves aliases", () => {
  render(
    <Form
      type="measures(orders)"
      saved={[{ function: "SUM", column: "amount", alias: "revenue" }]}
    />,
  );
  expect(
    (screen.getByLabelText("Output column name") as HTMLInputElement).value,
  ).toBe("revenue");
  expect(offered(screen.getByRole("combobox", { name: "Column" }))).toEqual([
    "id",
    "amount",
  ]);
  fireEvent.click(screen.getByText("Add a measure"));
  expect(
    screen.getAllByLabelText("Function", { selector: "select" }),
  ).toHaveLength(2);
});

it("keeps advanced SQL editable without silently replacing it with form state", () => {
  const change = vi.fn();
  render(
    <GuidedParameter
      type="conditions(orders)"
      label="custom"
      value="amount > 5"
      schemas={schemas}
      onChange={change}
    />,
  );
  expect(
    (screen.getByLabelText(/Advanced SQL/) as HTMLInputElement).value,
  ).toBe("amount > 5");
  fireEvent.change(screen.getByLabelText(/Advanced SQL/), {
    target: { value: "amount > 10" },
  });
  expect(change).toHaveBeenCalledWith("amount > 10");
  expect(screen.queryByText("Add condition")).toBeNull();
});

it("chooses columns with checkboxes, in the order they are checked", () => {
  render(<Form type="group_columns(orders)" saved={["missing"]} />);
  // A saved name the input lacks stays listed so it can be unchecked.
  fireEvent.click(screen.getByRole("checkbox", { name: "missing" }));
  fireEvent.click(screen.getByRole("checkbox", { name: /^status/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /^id/ }));
  expect(screen.getByRole("status").textContent).toBe('["status","id"]');
  expect(screen.queryByRole("checkbox", { name: "missing" })).toBeNull();
});

it("offers the variables of the environment as a condition value", () => {
  const change = vi.fn();
  const variable = (type: string, value: Json) => ({
    type,
    description: "",
    environments: {},
    errors: [],
    warnings: [],
    values: { dev: { value } },
    usages: [],
  });
  render(
    <GuidedParameter
      type="conditions(orders)"
      label="condition"
      value={{ column: "amount", operator: ">=", value: "10" }}
      schemas={schemas}
      expressionVariables={{
        environment: "dev",
        summary: {
          file_error: null,
          undeclared: {},
          diagnostics: [],
          warnings: [],
          declarations: {
            threshold: variable("number", 20),
            schema_name: variable("identifier", "DEMO"),
          },
        },
      }}
      onChange={change}
    />,
  );
  const source = screen.getByLabelText("Value source") as HTMLSelectElement;
  // Only variables an expression can bind are offered, with their value.
  expect([...source.options].map((o) => o.textContent)).toEqual([
    "Fixed value",
    "threshold · 20",
  ]);
  fireEvent.change(source, { target: { value: "threshold" } });
  expect(change).toHaveBeenCalledWith({
    column: "amount",
    operator: ">=",
    value: "{{ var.threshold }}",
  });
});
