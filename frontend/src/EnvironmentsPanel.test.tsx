// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import EnvironmentsPanel from "./EnvironmentsPanel";
import type { Environment } from "./types";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const environments: Environment[] = [
  {
    id: "dev",
    label: "Development",
    color: "#31a878",
    confirm_before_run: false,
    feeds_catalog: false,
  },
  {
    id: "prod",
    label: "Production",
    color: "#e05252",
    confirm_before_run: true,
    feeds_catalog: true,
  },
];

it("displays the Feeds the catalog badge, warns when switching it, and warns when deleting the catalog environment", () => {
  render(
    <EnvironmentsPanel environments={environments} refresh={async () => {}} />,
  );

  // Badge appears on Production card.
  expect(screen.getByText("Feeds the catalog")).toBeTruthy();

  // Editing Development and checking Feeds the catalog explains it removes it from Production.
  fireEvent.click(screen.getByRole("button", { name: "Edit · Development" }));
  const checkbox = screen.getByLabelText("Feeds the catalog");
  expect((checkbox as HTMLInputElement).checked).toBe(false);
  fireEvent.click(checkbox);
  expect(
    screen.getByText(
      /Only one environment feeds the catalog\. Saving removes this setting from Production\./,
    ),
  ).toBeTruthy();

  // Close edit dialog and open delete dialog on Production.
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete · Production" }));
  expect(
    screen.getByText(/This environment feeds the catalog\. Deleting it leaves/),
  ).toBeTruthy();
});
