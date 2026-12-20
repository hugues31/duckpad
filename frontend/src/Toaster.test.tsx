// @vitest-environment happy-dom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Toaster } from "./Toaster";
import { clearToasts, EXIT_DURATION, MAX_TOASTS, toast } from "./toasts";

beforeEach(() => {
  vi.useFakeTimers();
  render(<Toaster />);
});
afterEach(() => {
  cleanup();
  act(clearToasts);
  vi.useRealTimers();
});

const shown = () =>
  [...document.querySelectorAll(".toast-slot:not(.leaving) .toast")].map(
    (item) => item.textContent,
  );
const advance = (milliseconds: number) =>
  act(() => vi.advanceTimersByTime(milliseconds));

it("stacks the newest toast last and lets the oldest leave past the limit", () => {
  act(() => {
    for (let index = 1; index <= MAX_TOASTS + 1; index++)
      toast.success(`Toast ${index}`);
  });
  expect(shown()).toEqual(["Toast 2", "Toast 3", "Toast 4"]);
  expect(document.querySelectorAll(".toast")).toHaveLength(4);
  advance(EXIT_DURATION);
  expect(document.querySelectorAll(".toast")).toHaveLength(3);
});

it("replaces toasts sharing a key and counts a repeated message", () => {
  act(() => {
    toast.success("Node deleted", { key: "history" });
    toast.success("Change undone", { key: "history" });
    toast.info("Nothing to undo");
    toast.info("Nothing to undo");
  });
  expect(shown()).toEqual(["Change undone", "Nothing to undo×2"]);
});

it("announces errors as alerts and other outcomes as statuses", () => {
  act(() => {
    toast.error(new Error("Save failed"));
    toast.warning("Nothing pasted", { description: "Choose other nodes" });
  });
  expect(screen.getByRole("alert")).toHaveProperty(
    "textContent",
    "Save failed",
  );
  expect(screen.getByRole("status").textContent).toBe(
    "Nothing pastedChoose other nodes",
  );
});

it("holds its countdown while pointed at, then leaves once its time is up", () => {
  act(() => {
    toast.success("Branch created");
  });
  advance(4000);
  const toaster = document.querySelector(".toaster")!;
  fireEvent.pointerEnter(toaster, { pointerType: "mouse" });
  expect(toaster.hasAttribute("data-paused")).toBe(true);
  advance(10_000);
  expect(shown()).toEqual(["Branch created"]);
  fireEvent.pointerLeave(toaster, { pointerType: "mouse" });
  advance(999);
  expect(shown()).toEqual(["Branch created"]);
  advance(1);
  expect(shown()).toEqual([]);
  advance(EXIT_DURATION);
  expect(document.querySelector(".toaster")).toBeNull();
});

it("gives an offered action more time, runs it once and closes on Escape", () => {
  const undo = vi.fn();
  act(() => {
    toast.success("Node deleted", { action: { label: "Undo", run: undo } });
    toast.info("Branch opened");
  });
  advance(6000);
  expect(shown()).toEqual(["Node deletedUndo"]);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(undo).toHaveBeenCalledOnce();
  expect(shown()).toEqual([]);

  act(() => {
    toast.info("Branch opened");
  });
  fireEvent.keyDown(screen.getByRole("status"), { key: "Escape" });
  expect(shown()).toEqual([]);
});
