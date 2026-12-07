// @vitest-environment happy-dom
import { useState } from "react";
import { afterEach, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import ColumnChecklist from "./ColumnChecklist";

afterEach(cleanup);

const columns = [
  { name: "site", type: "VARCHAR" },
  ...Array.from({ length: 60 }, (_, index) => ({
    name: `vibration_${String(index + 1).padStart(2, "0")}`,
    type: "DOUBLE",
  })),
  { name: "model", type: "VARCHAR" },
];

function Form({ wide = true }: { wide?: boolean }) {
  const [value, setValue] = useState(["site", "model"]);
  return (
    <>
      <ColumnChecklist
        legend="Group by columns"
        columns={wide ? columns : columns.slice(0, 5)}
        value={value}
        onChange={setValue}
      />
      <output>{value.join(",")}</output>
    </>
  );
}
const button = (name: string) => screen.getByRole("button", { name });

it("lists a short schema as plain checkboxes", () => {
  render(<Form wide={false} />);
  // The saved column this input lacks comes last.
  expect(screen.getAllByRole("checkbox")).toHaveLength(6);
  expect(screen.queryByLabelText("Filter column names")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

it("ticks and clears the columns a filter shows, in schema order", () => {
  render(<Form />);
  expect(screen.getAllByRole("checkbox")).toHaveLength(62);
  const filter = screen.getByLabelText("Filter column names");
  fireEvent.change(filter, { target: { value: "vibration_0" } });
  expect(screen.getAllByRole("checkbox")).toHaveLength(9);
  fireEvent.click(screen.getByRole("checkbox", { name: /^vibration_05/ }));
  fireEvent.click(button("Select shown (8)"));
  expect(screen.getByRole("status").textContent).toBe(
    "site,model,vibration_05,vibration_01,vibration_02,vibration_03,vibration_04,vibration_06,vibration_07,vibration_08,vibration_09",
  );
  fireEvent.click(button("Clear shown (9)"));
  expect(screen.getByRole("status").textContent).toBe("site,model");
  fireEvent.change(filter, { target: { value: "no such column" } });
  expect(screen.getByText("No columns match this filter")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /shown/ })).toBeNull();
});

it("shows only the selected columns on request", () => {
  render(<Form />);
  fireEvent.click(button("Show selected (2)"));
  expect(
    screen
      .getAllByRole("checkbox")
      .map((box) => box.parentElement?.textContent),
  ).toEqual(["siteVARCHAR", "modelVARCHAR"]);
  // Unchecking the last selected column brings every column back.
  fireEvent.click(screen.getByRole("checkbox", { name: /^site/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /^model/ }));
  expect(screen.getAllByRole("checkbox")).toHaveLength(62);
  expect(screen.queryByRole("button", { name: /^Show/ })).toBeNull();
});
