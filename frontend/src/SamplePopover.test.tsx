// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SamplePopover } from "./SamplePopover";
import { ALL_ROWS } from "./samples";

vi.mock("./useFilterMatchCount", () => ({
  useFilterMatchCount: () => ({ data: null, pending: false, error: "" }),
}));

afterEach(cleanup);

it("saves and applies only samples that views.json accepts", () => {
  const onApply = vi.fn();
  render(
    <SamplePopover
      worktree="w1"
      environment="dev"
      target={{ node: "orders", port: "result" }}
      columns={["amount"]}
      sample={ALL_ROWS}
      canEdit
      canCreateTest={false}
      onApply={onApply}
      onClose={() => {}}
      onSaveView={() => {}}
      onCreateTest={() => {}}
      onAddFilter={async () => {}}
    />,
  );
  const save = screen.getByRole("button", { name: "Save as view…" });
  const apply = screen.getByRole("button", { name: "Apply" });
  const rows = screen.getByLabelText("Number of rows");
  fireEvent.click(screen.getByRole("button", { name: "Random" }));
  fireEvent.change(rows, { target: { value: "2.5" } });
  expect(screen.getByRole("alert").textContent).toBe(
    "Rows: enter a whole number from 1 to 10,000.",
  );
  expect(
    [save, apply].map((button) => button.hasAttribute("disabled")),
  ).toEqual([true, true]);
  fireEvent.change(rows, { target: { value: "5" } });
  fireEvent.change(screen.getByLabelText("Seed"), {
    target: { value: "3000000000" },
  });
  expect(apply.hasAttribute("disabled")).toBe(true);
  fireEvent.change(screen.getByLabelText("Seed"), { target: { value: "42" } });
  fireEvent.change(screen.getByLabelText("Filter"), {
    target: { value: "x".repeat(4001) },
  });
  expect(save.hasAttribute("disabled")).toBe(true);
  fireEvent.change(screen.getByLabelText("Filter"), {
    target: { value: "amount > 1" },
  });
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(apply);
  expect(onApply).toHaveBeenCalledWith({
    method: "random",
    rows: 5,
    seed: 42,
    filter: "amount > 1",
  });
});
