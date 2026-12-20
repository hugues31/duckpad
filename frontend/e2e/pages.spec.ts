import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Request } from "@playwright/test";
import { editOverview, signIn, toast } from "./helpers";

async function createProject(page: Page, name: string) {
  const response = await page.request.post("/api/projects", {
    data: { name: `${name} ${Date.now()}` },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as { id: string; project: string };
}

async function createBranch(page: Page, worktree: string, name: string) {
  const response = await page.request.post(
    `/api/worktrees/${worktree}/branches`,
    { data: { name } },
  );
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as { id: string };
}

/** Templates of a working branch whose label is `label`. */
async function templatesLabeled(page: Page, worktree: string, label: string) {
  const snapshot = await (
    await page.request.get(`/api/worktrees/${worktree}`)
  ).json();
  return Object.values(
    snapshot.bundle.templates as Record<string, string>,
  ).filter((text) => text.includes(`@label ${label}`)).length;
}

test("project settings keep the open branch for Pipelines and stop polling it", async ({
  page,
}) => {
  await signIn(page);
  const project = await createProject(page, "Settings return");
  const branch = await createBranch(page, project.id, "feature/settings");
  await page.goto(`/worktrees/${branch.id}/flow`);
  await expect(page.getByLabel("Branch", { exact: true })).toHaveValue(
    branch.id,
  );
  await page
    .getByRole("link", { name: "Project settings", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Project settings", exact: true }),
  ).toBeVisible();
  const reads: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (/^\/api\/worktrees\/[^/]+(\/status)?$/.test(pathname))
      reads.push(pathname);
  });
  // The pipeline snapshot used to be read every second on this page.
  await page.waitForTimeout(2500);
  expect(reads).toEqual([]);
  await page.getByRole("link", { name: "Pipelines", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/worktrees/${branch.id}/flow`));
  await expect(page.getByLabel("Branch", { exact: true })).toHaveValue(
    branch.id,
  );
});

test("the library selects a project first, searches definitions and imports a single copy into the branch it was opened on", async ({
  page,
}) => {
  await signIn(page);
  const stamp = Date.now();
  const label = `Library probe ${stamp}`;
  const componentName = `Library summary ${stamp}`;
  const source = await createProject(page, "Library source");
  const snapshot = await (
    await page.request.get(`/api/worktrees/${source.id}`)
  ).json();
  const sourceName = snapshot.bundle.flow.name as string;
  const files = {
    ...snapshot.files,
    "templates/library_probe.sql": `-- @label ${label}\n-- @description Reusable filter probe.\n-- @input source\n-- @output result\n-- @param threshold: number = 10\nSELECT * FROM {{ source }};\n`,
    "components/library_summary.json": JSON.stringify({
      name: componentName,
      description: "Reusable summary component.",
      nodes: [],
      edges: [],
      inputs: {},
      outputs: {},
      parameters: {},
    }),
  };
  expect(
    (
      await page.request.put(`/api/worktrees/${source.id}`, {
        data: { revision: snapshot.revision, files },
      })
    ).ok(),
  ).toBeTruthy();
  const target = await createProject(page, "Library target");
  const branch = await createBranch(page, target.id, "feature/library");
  const library = page.getByRole("button", {
    name: "Import from a project",
    exact: true,
  });
  const dialog = page.getByRole("dialog", {
    name: "Import from a project",
    exact: true,
  });

  // Leave the main branch while its library is loading.
  await page.goto(`/worktrees/${branch.id}/flow`);
  await page.getByLabel("Branch", { exact: true }).selectOption(target.id);
  await expect(page).toHaveURL(new RegExp(`/worktrees/${target.id}/flow`));
  let release!: () => void;
  const loaded = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/library", async (route) => {
    await loaded;
    // The request is canceled when the dialog closes first.
    await route.continue().catch(() => undefined);
  });
  const settled = new Promise<void>((resolve) => {
    const done = (request: Request) => {
      if (request.url().endsWith("/api/library")) resolve();
    };
    page.on("requestfinished", done);
    page.on("requestfailed", done);
  });
  await library.click();
  await page.goBack();
  await expect(page).toHaveURL(new RegExp(`/worktrees/${branch.id}/flow`));
  release();
  await settled;
  await page.waitForTimeout(500);
  await expect(dialog).toHaveCount(0);
  await page.unroute("**/api/library");

  const imports: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/import"))
      imports.push(new URL(request.url()).pathname);
  });
  await library.click();

  // Step 1 lists source projects rather than dumping all nodes.
  const projectList = dialog.getByRole("listbox", { name: "Projects" });
  await expect(projectList).toBeVisible();
  await expect(dialog.getByText(label)).toHaveCount(0);
  expect(
    (
      await new AxeBuilder({ page })
        .include('[role="dialog"]')
        .withTags(["wcag2a", "wcag2aa"])
        .analyze()
    ).violations,
  ).toEqual([]);

  await dialog
    .getByRole("combobox", { name: "Search projects or nodes…" })
    .fill(sourceName);
  await projectList
    .getByRole("option", { name: new RegExp(sourceName) })
    .click();

  // Step 2 lists only the selected project's definitions with search, type filter and preview.
  const nodeList = dialog.getByRole("listbox", { name: sourceName });
  await expect(
    nodeList.getByRole("option", { name: new RegExp(componentName) }),
  ).toBeVisible();
  await expect(
    nodeList.getByRole("option", { name: new RegExp(label) }),
  ).toBeVisible();
  expect(
    (
      await new AxeBuilder({ page })
        .include('[role="dialog"]')
        .withTags(["wcag2a", "wcag2aa"])
        .analyze()
    ).violations,
  ).toEqual([]);

  await dialog
    .getByRole("group", { name: "Filter by type" })
    .getByRole("button", { name: /Templates/ })
    .click();
  await expect(
    nodeList.getByRole("option", { name: new RegExp(componentName) }),
  ).toHaveCount(0);
  await dialog
    .getByRole("combobox", { name: "Search templates and components…" })
    .fill("probe");
  await nodeList.getByRole("option", { name: new RegExp(label) }).click();
  const details = dialog.getByRole("region", { name: "Node type details" });
  await expect(details).toContainText("Reusable filter probe.");
  await expect(details).toContainText("threshold");

  await dialog
    .getByRole("button", { name: "Import independent copy", exact: true })
    .dblclick();
  await expect(toast(page, "Independent copy imported")).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "Import another copy", exact: true }),
  ).toBeVisible();
  await page.waitForTimeout(500);
  expect(imports).toEqual([`/api/worktrees/${branch.id}/import`]);
  expect(await templatesLabeled(page, branch.id, label)).toBe(1);
  expect(await templatesLabeled(page, target.id, label)).toBe(0);
});

test("a failed save is reported once, and a failed reload does not fail a save", async ({
  page,
}) => {
  await signIn(page);
  const project = await createProject(page, "Save reports");
  await page.goto(`/worktrees/${project.id}/flow`);
  const endpoint = `**/api/worktrees/${project.id}`;
  await page
    .getByRole("button", { name: "New SQL template", exact: true })
    .click();
  const dialog = page.getByRole("dialog", {
    name: "New SQL template",
    exact: true,
  });
  await expect(dialog.locator(".monaco-editor")).toBeVisible();
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "PUT")
      await route.fulfill({
        status: 503,
        json: { error: "Simulated save failure" },
      });
    else await route.continue();
  });
  await dialog.locator(".monaco-editor textarea").focus();
  await page.keyboard.insertText("-- Edited\n");
  await page.keyboard.press("ControlOrMeta+S");
  await expect(dialog.locator(".notice.error")).toHaveText(
    "Simulated save failure",
  );
  await expect(dialog.locator(".editor-save-state")).toHaveText(
    "Unsaved changes",
  );
  // Checked once: a toast would already be shown, and disappears later.
  expect(await page.locator(".toast").count()).toBe(0);
  // Closing tries once more and stays open; closing again leaves the edit.
  const close = dialog
    .locator("footer")
    .getByRole("button", { name: "Close", exact: true });
  await close.click();
  await expect(dialog.locator(".notice.error")).toHaveText(
    "Simulated save failure",
  );
  await close.click();
  await expect(dialog).toHaveCount(0);
  expect(await page.locator(".toast").count()).toBe(0);
  await page.unroute(endpoint);

  // Reading the saved state fails until the save is reported.
  let saved = false;
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "PUT") {
      await route.continue();
      saved = true;
    } else if (saved)
      await route.fulfill({ status: 500, json: { error: "Unavailable" } });
    else await route.continue();
  });
  await page.getByRole("link", { name: "Documentation", exact: true }).click();
  const panel = page.locator(".documentation-page");
  await (await editOverview(page)).fill("Saved despite reads");
  await panel
    .getByRole("button", { name: "Save changes", exact: true })
    .click();
  await expect(panel).toContainText("All changes saved");
  expect(await page.locator(".toast").count()).toBe(0);
  await page.unroute(endpoint);
  const snapshot = await (
    await page.request.get(`/api/worktrees/${project.id}`)
  ).json();
  expect(snapshot.bundle.documentation.project).toBe("Saved despite reads");
});

/** Open the example project with its results in the dev environment. */
async function openRunExample(page: Page) {
  await signIn(page);
  const example = await (
    await page.request.post("/api/example", { data: {} })
  ).json();
  const launched = await (
    await page.request.post(`/api/worktrees/${example.id}/runs`, {
      data: { environment: "dev" },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${launched.id}`)).json())
          .status,
      { timeout: 30000 },
    )
    .toBe("success");
  await page.goto(`/worktrees/${example.id}/flow?environment=dev`);
  const node = page
    .locator(".react-flow__node")
    .filter({ has: page.getByText("Paid orders", { exact: true }) });
  // Results loaded later would legitimately refresh the preview.
  await expect(node.locator(".node-row-count")).toContainText("rows");
  await expect(node.locator(".node-status.valid")).toHaveCount(0);
  return { worktree: example.id as string, node };
}

test("the results panel loads the node's rows once", async ({ page }) => {
  const { worktree, node } = await openRunExample(page);
  const nodeId = await node.getAttribute("data-id");
  const loads: string[] = [];
  page.on("request", (request) => {
    if (
      new URL(request.url()).pathname ===
      `/api/worktrees/${worktree}/preview/${nodeId}`
    )
      loads.push(request.url());
  });
  await node.click();
  await expect(page.locator(".preview-header .badge")).toHaveText("Valid");
  await page.setViewportSize({ width: 1000, height: 700 });
  await expect(page.locator(".react-flow__minimap")).toHaveCount(0);
  await page.setViewportSize({ width: 1512, height: 982 });
  // The executed SQL comes with the run in the Log, not with the rows.
  const results = page.getByRole("region", { name: "Results", exact: true });
  await results.getByRole("tab", { name: /^Log/ }).click();
  await results.getByText("Executed SQL", { exact: true }).click();
  await expect(results.locator(".executed-sql .monaco-editor")).toBeVisible();
  await page.waitForTimeout(1000);
  expect(loads).toHaveLength(1);
});

test("results headers sort the sample", async ({ page }) => {
  const { node } = await openRunExample(page);
  await node.click();
  const preview = page.locator(".preview-panel");
  const first = preview.locator(".data-table th button span").first();
  const column = (await first.textContent())!;
  await first.click();
  await expect(first).toHaveText(`${column} ↑`);
  await expect(preview.locator(".sample-chip")).toHaveText(`${column} ↑`);
});
