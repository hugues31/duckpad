// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { DEBUG_ASSISTANT_EVENT } from "./AskAssistant";
import ExecutionError from "./ExecutionError";
import type { NodeResult } from "./types";
import { I18n } from "./i18n";
import fr from "./locales/fr.json";

const { settings, editing } = vi.hoisted(() => ({
  settings: { enabled: false },
  editing: { worktree: null as unknown },
}));
vi.mock("./shell", () => ({
  useShell: () => ({ workspace: { assistant: settings } }),
}));
vi.mock("./worktree", () => ({ useOptionalWorktree: () => editing.worktree }));
afterEach(() => {
  cleanup();
  settings.enabled = false;
  editing.worktree = null;
});

const source = "-- @output result\nSELECT missing;";
const failure: NodeResult = {
  outputs: {},
  error: "Unknown column: missing",
  error_run: "failed-run",
  diagnostic: {
    source,
    message: "Unknown column: missing",
    line: 2,
    column: 8,
    executed_sql: "DESCRIBE SELECT missing",
  },
};

it.each([["fr", fr]] as const)(
  "explains a Python node's policy failure in %s",
  (language, labels) => {
    render(
      <I18n.Provider value={{ language, setLanguage: () => {} }}>
        <ExecutionError
          failure={{
            outputs: {},
            error: "Python execution is disabled",
            error_detail: { code: "python_disabled" },
          }}
          node="python"
          environment="dev"
          currentSource=""
          onEditCode={() => {}}
          onLog={() => {}}
        />
      </I18n.Provider>,
    );
    expect(screen.getByRole("alert").textContent).toContain(
      labels.error_python_disabled,
    );
  },
);

it("opens the saved source line and the log, but does not point into changed code", () => {
  const onEditCode = vi.fn(),
    onLog = vi.fn();
  const props = {
    failure,
    node: "query",
    environment: "dev",
    onEditCode,
    onLog,
  };
  const view = render(<ExecutionError {...props} currentSource={source} />);
  fireEvent.click(screen.getByRole("button", { name: "Open code at line 2" }));
  expect(onEditCode).toHaveBeenLastCalledWith(2);
  fireEvent.click(screen.getByRole("button", { name: "View log" }));
  expect(onLog).toHaveBeenCalledOnce();
  expect(
    screen.queryByRole("button", { name: "Ask the assistant" }),
  ).toBeNull();
  view.rerender(
    <ExecutionError {...props} currentSource={source + "\n-- edited"} />,
  );
  expect(
    screen.queryByRole("button", { name: "Open code at line 2" }),
  ).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Edit code" }));
  expect(onEditCode).toHaveBeenLastCalledWith(undefined);
});

it("offers a configured assistant with the failed run and node as context", () => {
  settings.enabled = true;
  const receive = vi.fn();
  window.addEventListener(DEBUG_ASSISTANT_EVENT, receive);
  try {
    render(
      <ExecutionError
        failure={failure}
        node="query"
        environment="dev"
        currentSource={source}
        onEditCode={() => {}}
        onLog={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Ask the assistant" }));
    expect(receive.mock.calls[0][0].detail).toMatchObject({
      node: "query",
      run: "failed-run",
      environment: "dev",
    });
  } finally {
    window.removeEventListener(DEBUG_ASSISTANT_EVENT, receive);
  }
});

it.each([["fr", fr]] as const)(
  "explains DuckDB catalog errors from their code in %s",
  (language, labels) => {
    editing.worktree = {
      id: "main",
      canEdit: true,
      snapshot: { worktree: { project: "sales" } },
    };
    const show = (failure: NodeResult) =>
      render(
        <MemoryRouter>
          <I18n.Provider value={{ language, setLanguage: () => {} }}>
            <ExecutionError
              failure={failure}
              node="query"
              environment="dev"
              currentSource=""
              onEditCode={() => {}}
            />
          </I18n.Provider>
        </MemoryRouter>,
      );
    const missing = show({
      outputs: {},
      error:
        'Catalog Error: Scalar Function with name "st_point" is not in the catalog, but it exists in the spatial extension.',
      error_detail: {
        code: "missing_extension",
        extension: "spatial",
        name: "st_point",
      },
    });
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain(
      labels.error_missing_extension
        .replace("{name}", "st_point")
        .replace("{extension}", "spatial"),
    );
    expect(alert.textContent).not.toContain(
      labels.missingFunctionExtensionHint,
    );
    expect(
      screen
        .getByRole("link", { name: labels.openExtensionSettings })
        .getAttribute("href"),
    ).toBe(
      "/projects/sales/settings/extensions?worktree=main&environment=dev&extension=spatial",
    );
    missing.unmount();
    // DuckDB's own text stays: it can suggest a function with a close name.
    const unknown =
      'Catalog Error: Scalar Function with name lenght does not exist!\nDid you mean "length"?';
    show({
      outputs: {},
      error: unknown,
      error_detail: { code: "unknown_function", function: "lenght" },
    });
    expect(screen.getByRole("alert").textContent).toContain(unknown);
    expect(screen.getByRole("alert").textContent).toContain(
      labels.missingFunctionExtensionHint,
    );
    expect(
      screen
        .getByRole("link", { name: labels.openExtensionSettings })
        .getAttribute("href"),
    ).toBe("/projects/sales/settings/extensions?worktree=main&environment=dev");
  },
);
