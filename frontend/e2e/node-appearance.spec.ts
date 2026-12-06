import { expect, test, type Page } from "@playwright/test";
import {
  autosaved,
  codePanel,
  codeSaved,
  createFilterProject,
  openCode,
} from "./helpers";

const node = (page: Page, id: string) =>
  page.locator(`.react-flow__node[data-id="${id}"] .pipeline-node`);
const suggestions = (page: Page) =>
  page.locator(".suggest-widget.visible .monaco-list-row");

test("the inspector saves an icon and a color in the node's code, and Undo reverts them", async ({
  page,
}) => {
  const { read } = await createFilterProject(page, (bundle) => {
    // Rows owns its code; the Filter stays linked to its shared template.
    delete bundle.flow.nodes[0].template;
    bundle.node_sql = {
      "nodes/rows.sql":
        "-- @label Rows\n-- @output result\nSELECT 1 AS amount;",
    };
  });
  const inspector = page.locator(".inspector");
  const library = inspector.getByRole("button", { name: /^Icon and color/ });
  const filter = node(page, "filtered");
  await expect(filter.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "filter",
  );
  await expect(library).toHaveText("filter");

  // A linked node styles its shared template: its palette entry follows.
  await library.click();
  await expect(inspector).toContainText(
    "Saved in the shared template's code as @icon and @color",
  );
  await inspector
    .getByRole("searchbox", { name: "Search icons…", exact: true })
    .fill("order");
  await autosaved(page, () =>
    inspector.getByRole("option", { name: "sort", exact: true }).click(),
  );
  await autosaved(page, () =>
    inspector.getByRole("option", { name: "green", exact: true }).click(),
  );
  await expect(library).toHaveText("sort · green");
  await expect(filter).toHaveClass(/node-color-green/);
  await expect(filter.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "sort",
  );
  const entry = page.locator(".palette-item", { hasText: /^Filter/ });
  await expect(entry.locator(".palette-icon")).toHaveClass(/node-color-green/);
  await expect(entry.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "sort",
  );
  const styled = (await read()).files["templates/filter.sql"];
  expect(styled).toContain("-- @icon sort\n");
  expect(styled).toContain("-- @color green\n");
  expect(styled).toContain("-- @input source\n");
  // Styling a node never makes its results stale.
  expect((await read()).files["templates/filter.sql"]).toContain(
    "SELECT * FROM {{ source }} WHERE {{ condition }};",
  );

  // Undo removes the color, the latest change; the icon stays.
  await page.keyboard.press("ControlOrMeta+Z");
  await expect(page.locator(".toast")).toContainText("Change undone");
  await expect(filter).not.toHaveClass(/node-colored/);
  await expect(filter.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "sort",
  );
  expect((await read()).files["templates/filter.sql"]).not.toContain("@color");

  // A node with its own code keeps the choice to itself, and can drop it.
  await node(page, "rows").locator(".node-shape").click();
  await expect(library).toHaveText("Default");
  await library.click();
  await expect(inspector).toContainText(
    "Saved in the node's code as @icon and @color",
  );
  await autosaved(page, () =>
    inspector.getByRole("option", { name: "database", exact: true }).click(),
  );
  await expect(node(page, "rows").locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "database",
  );
  expect((await read()).files["nodes/rows.sql"]).toBe(
    "-- @label Rows\n-- @icon database\n-- @output result\nSELECT 1 AS amount;",
  );
  await autosaved(page, () =>
    inspector
      .getByRole("option", { name: "Default icon", exact: true })
      .click(),
  );
  expect((await read()).files["nodes/rows.sql"]).toBe(
    "-- @label Rows\n-- @output result\nSELECT 1 AS amount;",
  );
});

test("the SQL editor suggests icon and color names with previews, and fixes an unknown one", async ({
  page,
}) => {
  const { read } = await createFilterProject(page, (bundle) => {
    bundle.flow.nodes[1] = {
      id: "filtered",
      params: {},
      position: { x: 350, y: 0 },
    };
    bundle.node_sql = {
      "nodes/filtered.sql":
        "-- @label Paid\n-- @input source\n-- @output result\nSELECT * FROM {{ source }};\n",
    };
  });
  const panel = await openCode(page);
  const editor = panel.locator(".monaco-editor");
  await expect(editor).toContainText("@label Paid");
  await editor.locator("textarea").focus();
  await page.keyboard.press("ControlOrMeta+Home");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");

  // The directive, then its names: each icon shows beside the list.
  await page.keyboard.type("-- @ic");
  await expect(suggestions(page)).toHaveText(["@icon"]);
  await page.keyboard.press("Tab");
  await expect(suggestions(page).first()).toHaveText(/^table/);
  // A hyphen is part of a name: the list stays open on it.
  await page.keyboard.type("left-j");
  await expect(suggestions(page)).toHaveText([/^left-join/]);
  const preview = page.locator(".suggest-details img");
  await expect(preview).toHaveAttribute("alt", "left-join");
  await codeSaved(page, () => page.keyboard.press("Tab"));
  await expect(node(page, "filtered").locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "left-join",
  );

  // Colors show their tone in the list; a space after the directive lists them.
  await page.keyboard.press("Enter");
  await page.keyboard.type("-- @color ");
  await expect(suggestions(page)).toHaveText([
    /^red/,
    /^orange/,
    /^yellow/,
    /^green/,
    /^teal/,
    /^blue/,
    /^purple/,
    /^pink/,
    /^gray/,
  ]);
  await expect(suggestions(page).first().locator(".colorspan")).toBeVisible();
  // An unknown name is only a warning: the node keeps its ports and its default color.
  await page.keyboard.press("Escape");
  await codeSaved(page, () => page.keyboard.type("grey"));
  await expect(editor.locator(".squiggly-warning")).not.toHaveCount(0);
  await expect(editor.locator(".squiggly-error")).toHaveCount(0);
  await expect(node(page, "filtered")).not.toHaveClass(/node-colored/);
  await expect(
    node(page, "filtered").locator(".react-flow__handle"),
  ).toHaveCount(2);
  await page.keyboard.press("ControlOrMeta+.");
  await expect(
    page.getByRole("listbox", { name: "Action Widget" }),
  ).toContainText("Change to gray");
  await codeSaved(page, () => page.keyboard.press("Enter"));
  await expect(editor.locator(".squiggly-warning")).toHaveCount(0);
  await expect(node(page, "filtered")).toHaveClass(/node-color-gray/);
  expect((await read()).files["nodes/filtered.sql"]).toBe(
    "-- @label Paid\n-- @icon left-join\n-- @color gray\n-- @input source\n-- @output result\nSELECT * FROM {{ source }};\n",
  );

  // Hovering a name shows what it stands for.
  await editor
    .locator(".view-line", { hasText: "@icon" })
    .locator("span", { hasText: /^left-join$/ })
    .hover({ force: true });
  await expect(page.locator(".monaco-hover:visible img")).toHaveAttribute(
    "alt",
    "left-join",
  );
});

test("a Python node declares its icon and its color as keywords of its class", async ({
  page,
}) => {
  const { id, endpoint, read } = await createFilterProject(page);
  const snapshot = await read();
  expect(
    (
      await page.request.put(
        `/api/projects/${snapshot.worktree.project}/python`,
        { data: { enabled: true } },
      )
    ).ok(),
  ).toBe(true);
  const bundle = snapshot.bundle!;
  bundle.flow.nodes[1] = {
    id: "filtered",
    language: "python",
    params: {},
    position: { x: 350, y: 0 },
  };
  bundle.node_sql = {
    // One keyword per line keeps each line short: the editor wraps long ones.
    "nodes/filtered.py": `import duckpad as dp
class Score(
    dp.Node,
    label="Score",
):
    def run(self, source: dp.Relation) -> dp.Relation:
        return source
`,
  };
  const saved = await page.request.put(endpoint, {
    data: { revision: snapshot.revision, bundle },
  });
  expect(saved.ok(), await saved.text()).toBe(true);
  await page.goto(`/worktrees/${id}/flow?node=filtered`);
  const score = node(page, "filtered");
  await expect(score.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "python",
  );

  // The library writes a keyword of the node class, after the label.
  const inspector = page.locator(".inspector");
  await inspector.getByRole("button", { name: /^Icon and color/ }).click();
  await autosaved(page, () =>
    inspector.getByRole("option", { name: "brain", exact: true }).click(),
  );
  await expect(score.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "brain",
  );
  expect((await read()).files["nodes/filtered.py"]).toContain(
    'class Score(\n    dp.Node,\n    label="Score",\n    icon="brain",\n):\n',
  );

  // The editor completes the keywords that are missing, then the names.
  const panel = await openCode(page);
  const editor = panel.locator(".monaco-editor");
  await expect(editor).toContainText('icon="brain"');
  await editor.locator("textarea").focus();
  await page.keyboard.press("ControlOrMeta+Home");
  for (let line = 1; line < 5; line++) await page.keyboard.press("ArrowDown");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type("co");
  await expect(suggestions(page)).toHaveText([/^color=/]);
  await page.keyboard.press("Tab");
  await expect(suggestions(page).first()).toHaveText(/^red/);
  await page.keyboard.type("pur");
  await codeSaved(page, () => page.keyboard.press("Tab"));
  await expect(score).toHaveClass(/node-color-purple/);
  // Inside a string, a hyphen keeps the list of names open.
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("End");
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowLeft");
  for (let step = 0; step < "brain".length; step++)
    await page.keyboard.press("Backspace");
  await page.keyboard.type("chart-b");
  await expect(suggestions(page)).toHaveText([/^chart-bar/]);
  await codeSaved(page, () => page.keyboard.press("Tab"));
  await expect(score.locator("[data-icon]")).toHaveAttribute(
    "data-icon",
    "chart-bar",
  );
  await expect(codePanel(page).locator(".squiggly-error")).toHaveCount(0);
  // An unknown name is an error, as for a type checker, and fixed as in SQL.
  await codeSaved(page, () => page.keyboard.type("s"));
  await expect(codePanel(page).locator(".squiggly-error")).not.toHaveCount(0);
  // The saved error also shows above the page, which shrinks the editor, and
  // Monaco closes its list of fixes when it lays out again: wait for that layout.
  await expect(page.locator(".banner.error")).toContainText(
    "Unknown icon 'chart-bars'",
  );
  await page.evaluate(
    () =>
      new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      ),
  );
  await page.keyboard.press("ControlOrMeta+.");
  await expect(
    page.getByRole("listbox", { name: "Action Widget" }),
  ).toContainText("Change to chart-bar");
  await codeSaved(page, () => page.keyboard.press("Enter"));
  await expect(codePanel(page).locator(".squiggly-error")).toHaveCount(0);
  expect((await read()).files["nodes/filtered.py"]).toContain(
    'class Score(\n    dp.Node,\n    label="Score",\n    icon="chart-bar",\n    color="purple"\n):\n',
  );
});
