import { expect, test, type Page } from "@playwright/test";
import { autosaved, createFilterProject, signIn } from "./helpers";
import type { Run, Snapshot } from "../src/types";

/** A run Northstar project, opened on the flow with Paid orders selected. */
async function openPaidOrders(page: Page) {
  await signIn(page);
  const example = await (
    await page.request.post("/api/example", { data: {} })
  ).json();
  await runProject(page, example.id);
  await page.goto(`/worktrees/${example.id}/flow?node=validated`);
  const panel = page.getByRole("region", { name: "Results", exact: true });
  await expect(panel.locator(".results-header .badge")).toHaveText("Valid");
  return { worktree: example.id as string, panel };
}

async function runProject(page: Page, worktree: string) {
  const launched = await (
    await page.request.post(`/api/worktrees/${worktree}/runs`, {
      data: { environment: "dev" },
    })
  ).json();
  let run: Run;
  await expect
    .poll(
      async () => {
        run = await (await page.request.get(`/api/runs/${launched.id}`)).json();
        return run.status;
      },
      { timeout: 45000 },
    )
    .toMatch(/success|partial_failure|failed/);
  return run!;
}

test("maximized results preserve the view and restore the previous workspace", async ({
  page,
}) => {
  const { panel } = await openPaidOrders(page);
  const maximize = panel.getByRole("button", { name: "Maximize results" });
  const restore = panel.getByRole("button", { name: "Restore results size" });
  const resizer = page.getByRole("separator", { name: "Resize data preview" });
  await resizer.focus();
  await resizer.press("ArrowUp");
  const original = await panel.boundingBox();
  const sizes = await page.evaluate(() =>
    localStorage.getItem("duckpad-panel-sizes"),
  );
  await expect(panel.locator(".preview-footer")).toContainText("1–100 / 107");
  const scroll = panel.locator(".data-scroll");
  await scroll.evaluate((element) => {
    element.scrollTop = 200;
    element.scrollLeft = 100;
  });
  const scrollTop = await scroll.evaluate((element) => element.scrollTop);
  expect(scrollTop).toBeGreaterThan(0);
  await maximize.focus();
  await maximize.press("Enter");
  await expect(restore).toBeFocused();
  await expect(restore).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".canvas")).toBeHidden();
  await expect(page.locator(".inspector")).toBeHidden();
  await expect(resizer).toBeHidden();
  const expanded = (await panel.boundingBox())!;
  expect(expanded.width).toBe(page.viewportSize()!.width);
  expect(expanded.height).toBeGreaterThan(original!.height);
  await restore.click();
  await expect.poll(() => panel.boundingBox()).toEqual(original);
  expect(await scroll.evaluate((element) => element.scrollTop)).toBe(scrollTop);
  await expect(page.locator(".canvas")).toBeVisible();
  await expect(page.locator(".inspector")).toBeVisible();
  expect(
    await page.evaluate(() => localStorage.getItem("duckpad-panel-sizes")),
  ).toBe(sizes);

  await panel.getByRole("button", { name: "Next", exact: true }).click();
  await expect(panel.locator(".preview-footer")).toContainText("101–107 / 107");
  // The pager updates before the new rows replace the previous page.
  await expect(panel.locator("tbody tr")).toHaveCount(7);
  const rows = await panel.locator("tbody").textContent();
  await maximize.click();
  await expect(panel.locator("tbody")).toHaveText(rows!);
  await expect(panel.locator(".preview-footer")).toContainText("101–107 / 107");

  // Escape first closes a nested popover, then restores the results panel.
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  const sample = page.getByRole("dialog", { name: "Sample", exact: true });
  await expect(sample).toBeInViewport();
  await sample
    .getByRole("textbox", { name: "Filter", exact: true })
    .press("Escape");
  await expect(sample).toHaveCount(0);
  await expect(restore).toBeVisible();
  await expect(panel.getByRole("button", { name: /^Sample:/ })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(maximize).toBeFocused();
  await expect(panel.locator(".preview-footer")).toContainText("101–107 / 107");

  await panel.getByRole("tab", { name: "Columns" }).click();
  await maximize.click();
  await restore.click();
  await expect(panel.getByRole("tab", { name: "Columns" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await panel.getByRole("tab", { name: "Data", exact: true }).click();
  await maximize.click();
  await panel
    .getByRole("button", { name: /^Explain this value:/ })
    .first()
    .click();
  await expect(
    page.getByRole("complementary", { name: "Lineage", exact: true }),
  ).toBeVisible();
  await expect(maximize).toBeVisible();
});

test("on short screens the results grow up to the canvas search and controls", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  const { panel } = await openPaidOrders(page);
  const resizer = page.getByRole("separator", { name: "Resize data preview" });
  const search = page.locator(".canvas-search .search");
  const controls = page.locator(".canvas-control-groups");
  const tallest = async () => {
    await resizer.focus();
    await resizer.press("End");
    const results = (await panel.boundingBox())!;
    const field = (await search.boundingBox())!;
    const zoom = (await controls.boundingBox())!;
    expect(Number(await resizer.getAttribute("aria-valuenow"))).toBe(
      Number(await resizer.getAttribute("aria-valuemax")),
    );
    // Only the node search and the zoom controls stay above the results.
    expect(zoom.y).toBeGreaterThanOrEqual(field.y + field.height);
    expect(results.y).toBeGreaterThanOrEqual(zoom.y + zoom.height);
    expect(results.y - field.y).toBeLessThan(field.height + zoom.height + 40);
    return results;
  };
  // The previous limit kept 300 pixels of canvas: 204 pixels of results here.
  expect((await tallest()).height).toBeGreaterThan(340);
  await page.getByRole("button", { name: "Zoom in", exact: true }).click();

  // The sample popover opens on the side with room, below the workspace toolbar.
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  const sample = page.getByRole("dialog", { name: "Sample", exact: true });
  await expect(sample).toBeInViewport({ ratio: 1 });
  await sample.getByRole("button", { name: "Close", exact: true }).click();
  await expect(sample).toHaveCount(0);

  // Node search results open over the results.
  await page.getByRole("combobox", { name: /^Find a node/ }).fill("Customers");
  await page
    .getByRole("listbox", { name: /^Find a node/ })
    .getByRole("option", { name: /^Customers/ })
    .click();
  await expect(page.locator(".react-flow__node.selected")).toContainText(
    "Customers",
  );

  // A stacked toolbar lowers the canvas, and the limit follows it. Depending on
  // the fonts, the tabs stack from 860 to 905 pixels, so stay well below.
  await page.setViewportSize({ width: 760, height: 600 });
  await expect(page.locator(".flow-toolbar")).toHaveAttribute(
    "data-stacked",
    "true",
  );
  await tallest();
});

for (const width of [820, 390]) {
  test(`empty results maximize and reopen docked at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    await signIn(page);
    const example = await (
      await page.request.post("/api/example", { data: {} })
    ).json();
    await page.goto(`/worktrees/${example.id}/flow?node=validated`);
    // On phones the inspector covers the workspace until it is put away.
    if (width <= 600)
      await page.getByRole("button", { name: "Toggle inspector" }).click();
    const panel = page.getByRole("region", { name: "Results", exact: true });
    const maximize = panel.getByRole("button", { name: "Maximize results" });
    const original = await panel.boundingBox();
    await maximize.click();
    const restore = panel.getByRole("button", { name: "Restore results size" });
    await expect(restore).toBeInViewport();
    const expanded = (await panel.boundingBox())!;
    expect(expanded.width).toBe(width);
    expect(expanded.height).toBeGreaterThan(original!.height);
    // The covered canvas takes neither focus nor shortcuts, and Escape
    // restores the panel even when nothing inside it has the focus.
    await expect(page.locator(".canvas")).toHaveAttribute("inert");
    await page.evaluate(() => (document.activeElement as HTMLElement).blur());
    await page.keyboard.press("m");
    await page.keyboard.press("Escape");
    await expect(maximize).toBeVisible();
    expect(await panel.boundingBox()).toEqual(original);
    await expect(page.locator(".pipeline-node.is-muted")).toHaveCount(0);
    await maximize.click();
    await panel.getByRole("tab", { name: "Log", exact: true }).click();
    await panel.getByRole("button", { name: "Hide results" }).click();
    await expect(panel).toBeHidden();
    const toggle = page.getByRole("button", { name: "Toggle results" });
    await expect(toggle).toBeFocused();
    await toggle.press("Enter");
    await expect(maximize).toBeVisible();
    expect(await panel.boundingBox()).toEqual(original);
    await expect(
      panel.getByRole("tab", { name: "Log", exact: true }),
    ).toHaveAttribute("aria-selected", "true");
  });
}

test("a sample filters, sorts and limits displayed rows without changing the result", async ({
  page,
}) => {
  const { panel, worktree } = await openPaidOrders(page);
  await expect(panel.locator(".preview-footer")).toContainText("1–100 / 107");
  await panel.getByRole("button", { name: /^Sample: all rows/ }).click();
  const popover = page.getByRole("dialog", { name: "Sample", exact: true });
  await popover
    .getByRole("textbox", { name: "Filter", exact: true })
    .fill("channel = 'Partner' AND amount > 300");
  await expect(popover.getByRole("status")).toHaveText("16 matching rows");
  await popover.getByRole("button", { name: "Column", exact: true }).click();
  await popover
    .getByLabel("Sort column", { exact: true })
    .selectOption("amount");
  await popover
    .getByLabel("Sort direction", { exact: true })
    .selectOption("desc");
  await popover.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(popover).toHaveCount(0);
  await expect(panel.locator(".sample-chip")).toHaveText([
    "channel = 'Partner' AND amount > 300",
    "amount ↓",
  ]);
  await expect(panel.locator(".preview-footer")).toContainText(
    "16 of 107 rows match the sample",
  );
  const amounts = panel.locator(".data-table tbody tr td:nth-child(5)");
  await expect(amounts.first()).toHaveText("499");
  // Rows keep their identity, so a filtered value can still be explained.
  await panel
    .getByRole("button", { name: /Explain this value: amount, rows \d+, 499/ })
    .click();
  const lineage = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(lineage.locator(".lineage-step.root")).toContainText("499");
  await lineage.getByRole("button", { name: "Close", exact: true }).click();
  await expect(lineage).toHaveCount(0);

  // The sample is remembered for this user and output after a reload.
  await page.reload();
  await expect(panel.locator(".sample-chip")).toHaveCount(2);
  await panel
    .getByRole("button", { name: "Remove filter", exact: true })
    .click();
  await expect(panel.locator(".preview-footer")).toContainText("/ 107");

  const searched = page.waitForResponse(
    (response) =>
      response.url().includes("/preview/") &&
      new URL(response.url()).searchParams.get("search") === "Juniper",
  );
  await panel
    .getByRole("textbox", { name: "Search all columns…", exact: true })
    .fill("Juniper");
  const searchedRows = await (await searched).json();
  await expect(panel.locator(".preview-footer")).toContainText(
    "of 107 rows match",
  );
  await expect(panel.locator(".data-table tbody tr")).toHaveCount(
    searchedRows.rows.length,
  );
  expect(searchedRows.rows.length).toBeGreaterThan(0);
  for (const row of await panel.locator(".data-table tbody tr").all())
    await expect(row).toContainText("Juniper Studio");

  await panel.getByRole("button", { name: "Clear", exact: true }).click();
  await expect(panel.locator(".preview-footer")).toContainText("1–100 / 107");
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  await popover.getByRole("button", { name: "Random", exact: true }).click();
  await popover.getByLabel("Number of rows", { exact: true }).fill("5");
  await popover.getByLabel("Seed", { exact: true }).fill("42");
  await popover.getByLabel("Filter", { exact: true }).fill("amount > 450");
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await popover.getByRole("button", { name: "Copy SQL", exact: true }).click();
  await expect(popover.getByText("SQL copied", { exact: true })).toBeVisible();
  const sql = await page.evaluate(() => navigator.clipboard.readText());
  await popover.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(
    panel.getByRole("button", { name: /^Sample: 5 random rows/ }),
  ).toBeVisible();
  await expect(panel.locator(".preview-footer")).toContainText("1–5 / 5");
  // Reuse the copied query on the same input and compare its sorted values with the grid.
  const copied = await page.request.post(
    `/api/worktrees/${worktree}/draft-preview/net`,
    {
      data: {
        environment: "dev",
        code: `-- @input orders\n-- @input fees\n-- @output result\n${sql}`,
      },
    },
  );
  expect(copied.ok()).toBe(true);
  const [output] = (await copied.json()).outputs;
  expect(output.count).toBe(5);
  await expect(amounts).toHaveText(
    output.rows.map((row: unknown[]) => String(row[3])),
  );
  const random = await panel.locator(".data-table tbody").textContent();
  await page.reload();
  await expect(panel.locator(".preview-footer")).toContainText("1–5 / 5");
  await expect(panel.locator(".data-table tbody")).toHaveText(random!);

  // An invalid filter is reported, with a reset, instead of being dropped.
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  await popover
    .getByRole("textbox", { name: "Filter", exact: true })
    .fill("missing_column > 1");
  await expect(popover.getByRole("status")).toContainText("Unknown column");
  await popover.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(panel.getByRole("alert")).toContainText("Unknown column");
  await panel.getByRole("button", { name: "Reset", exact: true }).click();
  await expect(panel.locator(".preview-footer")).toContainText("1–100 / 107");
});

test("a rerun that shrinks the result returns to a page that exists", async ({
  page,
}) => {
  test.slow(); // Four pipeline runs.
  const { worktree, panel } = await openPaidOrders(page);
  const range = panel.locator(".preview-footer .row > span");
  const rows = panel.locator(".data-table tbody tr");
  const previous = panel.getByRole("button", { name: "Previous", exact: true });
  const next = panel.getByRole("button", { name: "Next", exact: true });
  const rerunWithStatus = async (status: string) => {
    const inspector = page.locator(".inspector");
    await autosaved(page, () =>
      inspector.getByRole("textbox", { name: /status/ }).fill(status),
    );
    await runProject(page, worktree);
  };
  await expect(range).toHaveText("1–100 / 107");
  await expect(previous).toBeDisabled();
  await next.click();
  await expect(range).toHaveText("101–107 / 107");
  await expect(rows).toHaveCount(7);
  await expect(next).toBeDisabled();
  await previous.click();
  await expect(range).toHaveText("1–100 / 107");
  await next.click();
  await expect(range).toHaveText("101–107 / 107");

  await rerunWithStatus("refunded");
  await expect(range).toHaveText("1–13 / 13");
  await expect(rows).toHaveCount(13);
  await expect(rows.first().locator(".row-number")).toHaveText("1");
  await expect(panel.getByText("No rows match these filters")).toHaveCount(0);
  await expect(previous).toBeDisabled();
  await expect(next).toBeDisabled();

  // Growing again keeps the first page; an empty result has no page at all.
  await rerunWithStatus("paid");
  await expect(range).toHaveText("1–100 / 107");
  await next.click();
  await expect(range).toHaveText("101–107 / 107");
  await rerunWithStatus("unknown");
  await expect(range).toHaveText("0 / 0");
  await expect(panel.getByText("No rows match these filters")).toBeVisible();
  await expect(previous).toBeDisabled();
  await expect(next).toBeDisabled();
});

test("views are shared in views.json and samples become Filter nodes or tests", async ({
  page,
}) => {
  const { worktree, panel } = await openPaidOrders(page);
  await panel.getByRole("button", { name: /^Sample: all rows/ }).click();
  const popover = page.getByRole("dialog", { name: "Sample", exact: true });
  await popover
    .getByRole("textbox", { name: "Filter", exact: true })
    .fill("amount > 450");
  await popover
    .getByRole("button", { name: "Save as view…", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Save as a shared view" });
  await dialog.getByLabel("View name", { exact: true }).fill("Large orders");
  await dialog.getByRole("button", { name: "Save view", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(
    panel.getByRole("button", { name: "Large orders", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  const snapshot: Snapshot = await (
    await page.request.get(`/api/worktrees/${worktree}`)
  ).json();
  expect(JSON.parse(snapshot.files["views.json"])).toEqual({
    "validated:orders": [
      {
        name: "Orders to review",
        method: "first",
        filter: "amount > {{ var.review_threshold }}",
        order: [["amount", "desc"]],
      },
      { name: "Large orders", method: "first", filter: "amount > 450" },
    ],
  });
  await panel.getByRole("button", { name: "All rows", exact: true }).click();
  await expect(panel.locator(".preview-footer")).toContainText("/ 107");
  await panel
    .getByRole("button", { name: "Large orders", exact: true })
    .click();
  await expect(panel.locator(".preview-footer")).toContainText(
    "10 of 107 rows match",
  );

  // The same check becomes a warning test of the node, then its failing rows.
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  await popover
    .getByRole("button", {
      name: "Create a test from this filter",
      exact: true,
    })
    .click();
  const create = page.getByRole("dialog", {
    name: "Create a test from this filter",
  });
  await create.getByLabel("Test name", { exact: true }).fill("large_amount");
  await create
    .getByRole("button", { name: "Create test", exact: true })
    .click();
  await expect(create).toHaveCount(0);
  await expect
    .poll(async () => {
      const current: Snapshot = await (
        await page.request.get(`/api/worktrees/${worktree}`)
      ).json();
      return current.files["templates/validated_orders.sql"];
    })
    .toContain(
      "-- @test large_amount: warning\nSELECT * FROM {{ orders }} WHERE amount > 450;",
    );
  await runProject(page, worktree);
  await panel.getByRole("tab", { name: /^Tests/ }).click();
  const row = panel.locator(".test-row").filter({ hasText: "large_amount" });
  await expect(row).toContainText("Warning");
  await row
    .getByRole("button", { name: "Show the 10 failing rows", exact: true })
    .click();
  await expect(panel.getByRole("tab", { name: /^Data/ })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(panel.locator(".sample-chip.failing")).toContainText(
    "Test large_amount · failing rows",
  );
  await expect(panel.locator(".data-table tbody tr")).toHaveCount(10);

  // Add as a Filter node inserts a Filter reading this output.
  await panel.getByRole("button", { name: "Clear", exact: true }).click();
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  await popover
    .getByRole("button", { name: "Add as a Filter node", exact: true })
    .click();
  await expect
    .poll(async () => {
      const current: Snapshot = await (
        await page.request.get(`/api/worktrees/${worktree}`)
      ).json();
      return current.bundle!.flow.nodes.find(
        (node) => node.params.condition === "amount > 450",
      )?.preset;
    })
    .toBe("filter");
});

test("columns show types and descriptions at once, statistics on request", async ({
  page,
}) => {
  const { worktree, panel } = await openPaidOrders(page);
  await panel.getByRole("tab", { name: /^Columns/ }).click();
  const table = panel.locator(".columns-table");
  await expect(table.locator("tbody tr")).toHaveCount(9);
  await expect(table.locator("thead")).not.toContainText("Nulls");
  await panel
    .getByRole("button", { name: "Edit: Column documentation: amount" })
    .click();
  await panel
    .getByRole("textbox", { name: "Column documentation: amount" })
    .fill("Gross order amount in EUR.");
  await panel
    .getByRole("button", { name: "Save changes", exact: true })
    .click();
  await expect(
    panel.getByRole("textbox", { name: "Column documentation: amount" }),
  ).toHaveCount(0);
  await expect(table.locator("tbody tr").nth(3)).toContainText(
    "Gross order amount in EUR.",
  );
  const snapshot: Snapshot = await (
    await page.request.get(`/api/worktrees/${worktree}`)
  ).json();
  expect(snapshot.bundle!.documentation.columns!["validated:orders"]).toEqual({
    amount: "Gross order amount in EUR.",
  });
  await panel
    .getByRole("button", { name: "Compute statistics", exact: true })
    .click();
  await expect(panel.locator(".statistics-note")).toContainText(
    "Statistics of the 107 rows of this result",
  );
  await expect(table.locator("thead")).toContainText("Nulls");
  await expect(table.locator("tbody tr").nth(3)).toContainText("31 … 499");
  await expect(table.locator("tbody tr").nth(4)).toContainText("paid 107");
  // Statistics belong to the result: another visit shows them without computing again.
  await page.reload();
  await panel.getByRole("tab", { name: /^Columns/ }).click();
  await expect(panel.locator(".statistics-note")).toBeVisible();
  // Selecting a column name shows it in the data.
  await panel
    .getByRole("button", { name: "customer_name", exact: true })
    .click();
  await expect(panel.getByRole("tab", { name: /^Data/ })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("the log keeps the export execution and download alongside its input data", async ({
  page,
}) => {
  const { panel } = await openPaidOrders(page);
  await panel.getByRole("tab", { name: /^Log/ }).click();
  await expect(panel.locator(".run-summary")).toContainText("Succeeded");
  await expect(panel.locator(".run-summary")).toContainText(
    "current configuration",
  );
  const timeline = panel.locator(".log-timeline");
  await expect(timeline).toContainText("Started, inputs ready");
  await expect(timeline).toContainText("source ← Enrich orders");
  await expect(timeline).toContainText("Computed output orders");
  await expect(timeline).toContainText("Computed output overview");
  await expect(timeline).toContainText("Result available");
  await panel.locator(".executed-sql summary").click();
  await expect(panel.locator(".executed-sql .monaco-editor")).toBeVisible();
  // The canvas is centered on Paid orders; bring the export back into view.
  await page.getByRole("button", { name: "Fit view", exact: true }).click();
  await page.locator('.react-flow__node[data-id="export"] .node-shape').click();
  await expect(panel.getByRole("tab")).toHaveCount(5);
  await expect(
    panel.getByRole("tab", { name: "Data", exact: true }),
  ).toBeVisible();
  await expect(panel.getByRole("tab", { name: /^Log/ })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(panel.locator(".log-export")).toContainText(
    "The destination was written completely.",
  );
  // An export keeps no result that could tell its configuration changed.
  await expect(panel.locator(".run-summary")).not.toContainText(
    "configuration",
  );
  // The header offers the same download in every tab.
  await expect(
    panel.getByRole("button", { name: "Download exported data", exact: true }),
  ).toHaveCount(2);
  await expect(
    panel
      .locator(".log-export")
      .getByRole("button", { name: "Download exported data", exact: true }),
  ).toBeEnabled();
});

test("SQL copied from an input sample runs against that input on the inspected node", async ({
  page,
}) => {
  const { id, endpoint } = await createFilterProject(page);
  await runProject(page, id);
  await page.goto(`/worktrees/${id}/flow?node=output`);
  const panel = page.getByRole("region", { name: "Results", exact: true });
  await panel
    .getByLabel("Output", { exact: true })
    .selectOption("input:source");
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  const sample = page.getByRole("dialog", { name: "Sample", exact: true });
  await sample
    .getByLabel("Filter", { exact: true })
    .fill("input_only = 'input'");
  await expect(sample.getByRole("status")).toHaveText("1 matching rows");
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await sample.getByRole("button", { name: "Copy SQL", exact: true }).click();
  await expect(sample.getByText("SQL copied", { exact: true })).toBeVisible();
  const sql = await page.evaluate(() => navigator.clipboard.readText());
  expect(sql).toContain("FROM {{ source }}");
  const preview = await page.request.post(`${endpoint}/draft-preview/output`, {
    data: {
      environment: "dev",
      code: `-- @input source\n-- @output result\n${sql}`,
    },
  });
  expect(preview.ok()).toBe(true);
  const [output] = (await preview.json()).outputs;
  expect(output.rows).toEqual([[1, "input"]]);
});

test("failing rows drop an incompatible input sample before returning to output rows", async ({
  page,
}) => {
  const { id, endpoint } = await createFilterProject(page);
  const launch = await page.request.post(`${endpoint}/runs`, {
    data: { environment: "dev" },
  });
  expect(launch.ok()).toBe(true);
  const run = await launch.json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  await page.goto(`/worktrees/${id}/flow?node=output`);
  const panel = page.getByRole("region", { name: "Results", exact: true });
  await panel
    .getByLabel("Output", { exact: true })
    .selectOption("input:source");
  await panel.getByRole("button", { name: /^Sample:/ }).click();
  const sample = page.getByRole("dialog", { name: "Sample", exact: true });
  await sample
    .getByRole("textbox", { name: "Filter", exact: true })
    .fill("input_only = 'input'");
  await expect(sample.getByRole("status")).toHaveText("1 matching rows");
  await sample.getByRole("button", { name: "Apply", exact: true }).click();
  await panel.getByRole("tab", { name: /^Tests/ }).click();
  await panel.getByRole("button", { name: /Show the 1 failing row/ }).click();
  await expect(panel.locator(".sample-chip.failing")).toBeVisible();
  await panel.getByRole("button", { name: "Clear", exact: true }).click();
  await expect(panel.getByLabel("Output", { exact: true })).toHaveValue(
    "result",
  );
  await expect(panel.locator(".data-table tbody tr")).toHaveCount(1);
  await expect(panel.locator(".notice.error")).toHaveCount(0);
  await expect(panel.locator(".sample-chip")).toHaveCount(0);
});
