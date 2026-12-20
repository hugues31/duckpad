import { expect, test, type Page } from "@playwright/test";
import { fetchOrigin, signIn, toast } from "./helpers";
import en from "../src/locales/en.json" with { type: "json" };
import fr from "../src/locales/fr.json" with { type: "json" };

async function createProject(page: Page) {
  await signIn(page);
  const tree = await (
    await page.request.post("/api/projects", { data: { name: "Visual Git" } })
  ).json();
  const snapshot = await (
    await page.request.get(`/api/worktrees/${tree.id}`)
  ).json();
  snapshot.bundle.templates = {
    query:
      "-- @label Revenue\n-- @param minimum: number = 0\n-- @output result\nSELECT {{ minimum }} AS revenue;",
  };
  snapshot.bundle.flow.nodes = [
    {
      id: "revenue",
      template: "query",
      label: "Regional revenue",
      params: { minimum: 0 },
      position: { x: 80, y: 80 },
    },
  ];
  const response = await page.request.put(`/api/worktrees/${tree.id}`, {
    data: { revision: snapshot.revision, bundle: snapshot.bundle },
  });
  expect(response.ok()).toBeTruthy();
  await page.goto(`/worktrees/${tree.id}/flow`);
  await expect(
    page.getByTitle("New working branch", { exact: true }),
  ).toBeVisible();
  return tree;
}

async function change(page: Page, id: string, mutate: (bundle: any) => void) {
  const snapshot = await (
    await page.request.get(`/api/worktrees/${id}`)
  ).json();
  mutate(snapshot.bundle);
  const response = await page.request.put(`/api/worktrees/${id}`, {
    data: { revision: snapshot.revision, bundle: snapshot.bundle },
  });
  expect(response.ok()).toBeTruthy();
  return response.json();
}

async function openGit(page: Page, tab = "Branches") {
  await page.getByRole("link", { name: "History", exact: true }).click();
  await page
    .getByRole("button", { name: "Branches & synchronization", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Project Git workspace" });
  await dialog.getByRole("button", { name: tab, exact: true }).first().click();
  return dialog;
}

/** The comparison mode of the Flow tab: its bar, list of changes and details. */
function comparison(page: Page) {
  return {
    bar: page.getByRole("toolbar", { name: "Comparison actions" }),
    changes: page.locator(".comparison-changes"),
    details: page.locator(".comparison-details"),
    node: (id: string) =>
      page.locator(`.comparison-canvas .react-flow__node[data-id="${id}"]`),
  };
}

/** Show what one saved version changed, from the Git history. */
async function seeChanges(page: Page, commit: string) {
  await page.getByRole("link", { name: "History", exact: true }).click();
  await page.getByRole("button", { name: "Git history", exact: true }).click();
  await page
    .locator(".history-row")
    .filter({ hasText: commit.slice(0, 8) })
    .getByRole("button", { name: "See changes", exact: true })
    .click();
  return comparison(page);
}

test("new branch explains missing results and reviews a parameter change into its origin in one click", async ({
  page,
}) => {
  const main = await createProject(page);
  await change(page, main.id, (bundle) => {
    bundle.templates.query = bundle.templates.query.replace(
      "SELECT",
      "SELECT 1 AS id,",
    );
  });
  const initial = await (
    await page.request.post(`/api/worktrees/${main.id}/runs`, {
      data: { environment: "dev" },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${initial.id}`)).json())
          .status,
    )
    .toBe("success");
  await expect(
    page.getByRole("button", { name: "Git synchronization", exact: true }),
  ).toBeHidden();
  await page.getByTitle("New working branch", { exact: true }).click();
  const create = page.getByRole("dialog", { name: "New working branch" });
  await create
    .getByLabel("Branch name", { exact: true })
    .fill("experiment/quick-review");
  await create.getByRole("button", { name: "Create", exact: true }).click();
  await expect(create).toBeHidden();
  const banner = page.locator(".branch-results-notice");
  await expect(banner).toBeVisible();
  await expect(banner).toContainText("1 node");
  await page.locator('.react-flow__node[data-id="revenue"]').click();
  await page.getByLabel("minimum", { exact: true }).fill("10");
  await page.getByLabel("minimum", { exact: true }).blur();
  await banner.getByRole("button", { name: "Run", exact: true }).click();
  await expect(banner).toBeHidden();
  await expect(
    page.locator('.react-flow__node[data-id="revenue"]'),
  ).toContainText("1 row");
  let rowReads = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/data"))
      rowReads++;
  });
  await page
    .getByRole("button", { name: "Compare & merge", exact: true })
    .click();
  // The merge opens on the flow, the change marked on its node.
  const { bar, changes, node } = comparison(page);
  await expect(page).toHaveURL(/[?&]review=/);
  await expect(bar).toContainText("experiment/quick-review");
  await expect(bar.locator(".branch-chip").last()).toHaveText("main");
  await expect(changes.locator(".change-item")).toHaveCount(1);
  await expect(changes.locator(".change-item")).toContainText(
    "Regional revenue",
  );
  await expect(changes.locator(".change-line-values")).toHaveText("0 → 10");
  await expect(node("revenue").locator(".change-badge")).toHaveText(
    "~ Modified",
  );
  const impact = page.getByRole("region", { name: "Data impact" });
  await expect(
    impact.getByRole("button", { name: "Calculate row changes" }),
  ).toBeVisible();
  expect(rowReads).toBe(0);
  await impact.getByLabel("Comparison key").selectOption("id");
  await impact.getByRole("button", { name: "Calculate row changes" }).click();
  await expect(impact.locator(".data-counts")).toContainText("1 row changed");
  // An example row shows the old value struck out next to the new one.
  await expect(impact.locator("td.changed del")).toHaveText("0");
  await expect(impact.locator("td.changed")).toContainText("10");
  expect(rowReads).toBe(1);
  await bar.getByRole("button", { name: "Merge into main" }).click();
  await expect(bar).toContainText("experiment/quick-review merged into main");
  const merged = await (
    await page.request.get(`/api/worktrees/${main.id}`)
  ).json();
  expect(merged.bundle.flow.nodes[0].params.minimum).toBe(10);
  const source = (
    await (await page.request.get("/api/workspace")).json()
  ).worktrees.find(
    (w: any) =>
      w.project === main.project && w.branch === "experiment/quick-review",
  );
  await bar
    .getByRole("button", {
      name: "Delete branch experiment/quick-review",
      exact: true,
    })
    .click();
  await expect(page).toHaveURL(new RegExp(`/worktrees/${main.id}/flow`));
  await expect(
    page
      .getByRole("status")
      .filter({ hasText: "Branch experiment/quick-review deleted" }),
  ).toBeVisible();
  expect((await page.request.get(`/api/worktrees/${source.id}`)).status()).toBe(
    404,
  );
  expect(
    (
      await (
        await page.request.get(`/api/worktrees/${main.id}/git/branches`)
      ).json()
    ).some((b: any) => b.name === "experiment/quick-review"),
  ).toBe(false);
  await expect(
    page.getByRole("option", { name: "experiment/quick-review", exact: true }),
  ).toHaveCount(0);
  const branches = await openGit(page, "Branches");
  await expect(branches.locator(".git-branch-panel .git-commit")).toHaveCount(
    1,
  );
});

test("Branches confirms deletion, explains protections and redirects another session", async ({
  page,
}) => {
  const main = await createProject(page);
  const branch = async (name: string) =>
    (
      await page.request.post(`/api/worktrees/${main.id}/branches`, {
        data: { name },
      })
    ).json();
  const merged = await branch("already-merged");
  await change(page, merged.id, (b) => {
    b.flow.nodes[0].params.minimum = 4;
  });
  const proposal = await (
    await page.request.post(`/api/worktrees/${main.id}/git/reviews`, {
      data: { source: "refs/heads/already-merged" },
    })
  ).json();
  expect(
    (
      await page.request.post(
        `/api/worktrees/${main.id}/git/reviews/${proposal.id}/apply`,
        {
          data: {
            choices: proposal.choices,
            proposal_revision: proposal.proposal_revision,
          },
        },
      )
    ).ok(),
  ).toBeTruthy();
  const unmerged = await branch("unmerged");
  await change(page, unmerged.id, (b) => {
    b.flow.nodes[0].params.minimum = 8;
  });
  const destination = await branch("release");
  const current = await branch("open-branch");
  const moved = await branch("moved");
  await page.goto(`/worktrees/${current.id}/flow`);
  const observer = await page.context().newPage();
  await observer.goto(`/worktrees/${merged.id}/flow`);
  await expect(observer.locator(".react-flow__node")).toHaveCount(1);
  const dialog = await openGit(page, "Branches");
  await dialog.getByLabel("Destination branch").selectOption(destination.id);
  const row = (name: string) =>
    dialog.locator(".git-branch-panel .git-commit").filter({
      has: page
        .locator("strong")
        .filter({ hasText: new RegExp(`^${name}\\s*(· Current)?$`, "i") }),
    });
  for (const [name, reason] of [
    ["main", "The main branch is protected."],
    ["open-branch", "Open another branch"],
    ["release", "The destination branch is protected."],
    ["unmerged", "not merged into release"],
  ]) {
    await expect(
      row(name).getByRole("button", { name: "Delete", exact: true }),
    ).toBeDisabled();
    await expect(row(name)).toContainText(reason);
  }
  const remove = row("already-merged").getByRole("button", {
    name: "Delete",
    exact: true,
  });
  await expect(remove).toBeEnabled();
  await remove.click();
  const confirm = page.getByRole("dialog", {
    name: "Delete branch already-merged",
    exact: true,
  });
  await expect(confirm).toContainText(
    "Delete local branch already-merged and its worktree",
  );
  await confirm.getByRole("button", { name: "Cancel", exact: true }).click();
  expect(
    (await page.request.get(`/api/worktrees/${merged.id}`)).ok(),
  ).toBeTruthy();
  await remove.click();
  await confirm.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(confirm).toBeHidden();
  await expect(row("already-merged")).toHaveCount(0);
  // A branch that moves after the confirmation opened is kept, and its row says why.
  await row("moved")
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  await change(page, moved.id, (b) => {
    b.flow.nodes[0].params.minimum = 6;
  });
  await page
    .getByRole("dialog", { name: "Delete branch moved", exact: true })
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  await expect(
    page.getByRole("alert").filter({
      hasText: "Branch moved was kept: The branch changed. Review it again.",
    }),
  ).toBeVisible();
  await expect(row("moved")).toContainText("not merged into release");
  await expect(
    row("moved").getByRole("button", { name: "Delete", exact: true }),
  ).toBeDisabled();
  await expect(observer).toHaveURL(new RegExp(`/worktrees/${main.id}/flow`));
  await expect(
    observer.getByRole("status").filter({
      hasText: "Branch already-merged was deleted. The main branch is open.",
    }),
  ).toBeVisible();
  await observer.close();
});

test("invalid branch names explain how to recover in fr", async ({ page }) => {
  const tree = await createProject(page);
  await page.evaluate(() => localStorage.setItem("duckpad-language", "fr"));
  await page.reload();
  const labels = fr;
  await page.getByTitle(labels.newBranch, { exact: true }).click();
  const dialog = page.getByRole("dialog", { name: labels.newBranch });
  const name = dialog.getByLabel(labels.branchName, { exact: true });
  await expect(name).toHaveValue("");
  await expect(dialog).toContainText(labels.branchNameHint);
  await name.fill("experiment/");
  await dialog
    .getByRole("button", { name: labels.create, exact: true })
    .click();
  await expect(dialog.locator(".notice.error")).toHaveText(
    labels.error_invalid_branch_name,
  );
  await expect(name).toHaveValue("experiment/");
  const workspace = await (await page.request.get("/api/workspace")).json();
  expect(
    workspace.worktrees.filter((w: any) => w.project === tree.project),
  ).toHaveLength(1);
  await name.fill("experiment/my-change");
  await dialog
    .getByRole("button", { name: labels.create, exact: true })
    .click();
  await expect(dialog).toBeHidden();
  const after = await (await page.request.get("/api/workspace")).json();
  const branch = after.worktrees.find(
    (w: any) =>
      w.project === tree.project && w.branch === "experiment/my-change",
  );
  expect(branch).toBeTruthy();
  await expect(page).toHaveURL(new RegExp(`/worktrees/${branch.id}/flow`));
});

test("comparison mode shows what a save changed on the flow, hides moves until asked and writes nothing", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const tree = await createProject(page);
  const before = await (
    await page.request.get(`/api/worktrees/${tree.id}`)
  ).json();
  const changed = await change(page, tree.id, (b) => {
    b.flow.nodes[0].position.x += 100;
  });
  const writes: string[] = [];
  page.on("request", (request) => {
    if (request.method() !== "GET" && !request.url().includes("logout"))
      writes.push(request.url());
  });
  const { bar, changes, node } = await seeChanges(page, changed.commit);
  await expect(page).toHaveURL(new RegExp(`compareTo=${changed.commit}`));
  // A save is compared with its parent; a move alone is not a change to read.
  await expect(changes.locator(".comparison-empty")).toHaveText(
    "No differences",
  );
  await expect(node("revenue").locator(".change-badge")).toHaveCount(0);
  await changes.getByLabel("Show moved elements").check();
  await expect(changes.locator(".change-item")).toContainText(
    "Regional revenue",
  );
  await expect(node("revenue").locator(".change-badge")).toHaveText("Moved");
  await bar.getByRole("button", { name: "Swap A/B" }).click();
  await expect(page).toHaveURL(new RegExp(`compareFrom=${changed.commit}`));
  await expect(page).toHaveURL(new RegExp(`compareTo=${before.commit}`));
  await bar.getByRole("button", { name: "After", exact: true }).click();
  await page
    .getByRole("dialog", { name: "After" })
    .getByRole("button", { name: /^Working files/ })
    .click();
  await expect(page).toHaveURL(/compareTo=working/);
  await expect(
    bar.getByRole("button", { name: "After", exact: true }),
  ).toContainText("Working files");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(bar).toBeVisible();
  expect(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth <=
        document.documentElement.clientWidth + 2,
    ),
  ).toBeTruthy();
  await page.setViewportSize({ width: 1280, height: 720 });
  await bar.getByRole("button", { name: "Close comparison" }).click();
  await expect(page).not.toHaveURL(/compareTo/);
  await expect(page.locator(".flow-layout")).toBeVisible();
  expect(writes).toEqual([]);
  expect(errors).toEqual([]);
  expect(
    await (await page.request.get(`/api/runs?worktree=${tree.id}`)).json(),
  ).toEqual([]);
});

test("loaded comparison editors close and switch elements without disposing attached models", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const tree = await createProject(page);
  const changed = await change(page, tree.id, (bundle) => {
    bundle.templates.query = bundle.templates.query.replace(
      "AS revenue",
      "+ 1 AS revenue",
    );
    bundle.flow.nodes[0].params.minimum = 5;
  });
  for (let opening = 0; opening < 3; opening++) {
    const { bar, changes, details } = await seeChanges(page, changed.commit);
    const template = changes
      .locator(".change-item")
      .filter({ hasText: "SQL query" });
    const diff = details.locator(".monaco-diff-editor");
    for (let selection = 0; selection < 2; selection++) {
      await template.click();
      await details
        .getByRole("button", { name: "Show the code difference" })
        .click();
      await expect(diff).toBeVisible();
      await expect(diff.locator(".editor.modified")).toContainText(
        /\+\s*1\s+AS\s+revenue/,
      );
      if (selection === 0) {
        await changes
          .locator(".change-item")
          .filter({ hasText: "Regional revenue" })
          .click();
        await expect(diff).toHaveCount(0);
      }
    }
    await bar.getByRole("button", { name: "Swap A/B" }).click();
    await expect(diff).toHaveCount(0);
    await template.click();
    await details
      .getByRole("button", { name: "Show the code difference" })
      .click();
    await expect(diff.locator(".editor.original")).toContainText(
      /\+\s*1\s+AS\s+revenue/,
    );
    await expect(diff.locator(".editor.modified")).not.toContainText(
      /\+\s*1\s+AS\s+revenue/,
    );
    await bar.getByRole("button", { name: "Close comparison" }).click();
    await expect(bar).toBeHidden();
  }
  expect(errors).toEqual([]);
});

test("review and resolve a field conflict on the flow, review stale heads again, then integrate", async ({
  page,
}) => {
  const main = await createProject(page);
  const feature = await (
    await page.request.post(`/api/worktrees/${main.id}/branches`, {
      data: { name: "feature/revenue" },
    })
  ).json();
  await change(page, main.id, (b) => {
    b.flow.nodes[0].params.minimum = 10;
  });
  await change(page, feature.id, (b) => {
    b.flow.nodes[0].params.minimum = 20;
  });
  const dialog = await openGit(page, "Branches");
  await dialog
    .getByLabel("Source branch")
    .selectOption("refs/heads/feature/revenue");
  await dialog
    .getByRole("button", { name: "Review merge", exact: true })
    .click();
  await expect(dialog).toBeHidden();
  const { bar, node } = comparison(page);
  const conflicts = page.getByRole("region", { name: "Conflicts to resolve" });
  await expect(conflicts.locator("legend")).toContainText(
    "Regional revenue · minimum",
  );
  await expect(node("revenue").locator(".change-badge")).toHaveText(
    "! Conflict",
  );
  const merge = bar.getByRole("button", { name: "Merge into main" });
  await expect(merge).toBeDisabled();
  const keep = conflicts.getByRole("radio", { name: /Keep main’s version/ });
  const take = conflicts.getByRole("radio", {
    name: /Take feature\/revenue’s version/,
  });
  await expect(keep).toHaveAccessibleName(/10$/);
  await expect(take).toHaveAccessibleName(/20$/);
  await take.check();
  await expect(merge).toBeEnabled();
  // The conflict is resolved: the node shows the value the merge brings.
  await expect(node("revenue").locator(".change-badge")).toHaveText(
    "~ Modified",
  );
  await change(page, main.id, (b) => {
    b.documentation.project = "Concurrent edit";
  });
  await merge.click();
  await expect(page.locator(".comparison-error [role=alert]")).toContainText(
    "heads changed",
  );
  await page
    .getByRole("button", { name: "Review the merge again", exact: true })
    .click();
  // The new review replaces the previous one and starts without a choice.
  await expect(page.locator(".comparison-error")).toHaveCount(0);
  await expect(take).not.toBeChecked();
  await take.check();
  await expect(merge).toBeEnabled();
  await merge.click();
  await expect(bar).toContainText("feature/revenue merged into main");
  const result = await (
    await page.request.get(`/api/worktrees/${main.id}`)
  ).json();
  expect(result.bundle.flow.nodes[0].params.minimum).toBe(20);
  const history = await (
    await page.request.get(`/api/worktrees/${main.id}/git/history`)
  ).json();
  expect(history.items[0].parents).toHaveLength(2);
  // The merge commit compared with its first parent shows what it brought.
  const merged = await seeChanges(page, history.items[0].commit);
  await expect(merged.changes.locator(".change-line-values")).toHaveText(
    "10 → 20",
  );
});

test("configure origin, fetch, review first publication, integrate incoming changes and publish", async ({
  page,
}) => {
  const main = await createProject(page);
  const dialog = await openGit(page, "Git synchronization");
  await dialog
    .getByLabel("Repository URL")
    .fill(`https://example.invalid/e2e/${main.id.replaceAll("_", "-")}.git`);
  await dialog.getByLabel("Remote branch", { exact: true }).fill("main");
  await dialog.getByRole("button", { name: "Save configuration" }).click();
  await fetchOrigin(dialog);
  await expect(dialog).toContainText("Ready for first publication");
  await dialog.getByRole("button", { name: "Push", exact: true }).click();
  await dialog
    .getByRole("button", { name: "Publish reviewed commit", exact: true })
    .click();
  await expect(dialog.locator(".git-sync-summary")).toContainText("Up to date");
  const incoming = await (
    await page.request.post(`/api/worktrees/${main.id}/branches`, {
      data: { name: "incoming" },
    })
  ).json();
  await change(page, incoming.id, (b) => {
    b.documentation.project = "Incoming documentation";
  });
  let state = await (
    await page.request.get(`/api/worktrees/${incoming.id}/git/remote`)
  ).json();
  state = await (
    await page.request.put(`/api/worktrees/${incoming.id}/git/remote`, {
      data: {
        url: state.url,
        remote_branch: "main",
        config_revision: state.config_revision,
      },
    })
  ).json();
  const pushed = await page.request.post(
    `/api/worktrees/${incoming.id}/git/push`,
    { data: state },
  );
  expect(pushed.ok()).toBeTruthy();
  await dialog.getByRole("button", { name: "Reload state" }).click();
  await fetchOrigin(dialog);
  await expect(dialog.locator(".git-sync-summary")).toContainText("Behind");
  await dialog.getByRole("button", { name: "Pull" }).click();
  // Incoming changes open as a merge review on the flow.
  await expect(dialog).toBeHidden();
  const { bar, changes } = comparison(page);
  await expect(bar.locator(".branch-chip")).toHaveText(["origin/main", "main"]);
  await expect(changes.locator(".change-item")).toHaveText(/project/);
  await bar.getByRole("button", { name: "Merge into main" }).click();
  await expect(bar).toContainText("origin/main merged into main");
  await page
    .getByRole("button", { name: "Git synchronization", exact: true })
    .click();
  await expect(dialog.locator(".git-sync-summary")).toContainText("Ahead");
  await dialog.getByRole("button", { name: "Push", exact: true }).click();
  await dialog
    .getByRole("button", { name: "Publish reviewed commit", exact: true })
    .click();
  await expect(dialog.locator(".git-sync-summary")).toContainText("Up to date");
  // Pull fetches first and opens no empty review when nothing is incoming.
  await dialog.getByRole("button", { name: "Pull" }).click();
  await expect(dialog.getByRole("status")).toHaveText(
    "No incoming changes on origin.",
  );
  await expect(
    dialog.getByRole("button", { name: "Apply reviewed merge" }),
  ).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("button", { name: "Git synchronization", exact: true }),
  ).toContainText("↓0 ↑0");
});

test("outdated comparison responses cannot replace the latest selection", async ({
  page,
}) => {
  const main = await createProject(page);
  const first = await (
    await page.request.get(`/api/worktrees/${main.id}`)
  ).json();
  const second = await change(page, main.id, (b) => {
    b.flow.nodes[0].label = "Latest name";
  });
  await page.route("**/git/compare?**", async (route) => {
    const response = await route.fetch();
    if (new URL(route.request().url()).searchParams.get("b") === first.commit)
      await new Promise((resolve) => setTimeout(resolve, 500));
    await route.fulfill({ response }).catch(() => {});
  });
  await page.goto(
    `/worktrees/${main.id}/flow?compareFrom=${first.commit}&compareTo=${first.commit}`,
  );
  const { bar, changes } = comparison(page);
  await bar.getByRole("button", { name: "After", exact: true }).click();
  const picker = page.getByRole("dialog", { name: "After" });
  await picker
    .getByLabel("Another reference (commit, tag…)")
    .fill(second.commit);
  await picker.getByRole("button", { name: "Compare", exact: true }).click();
  await expect(changes).toContainText("Latest name");
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 700)));
  await expect(changes).toContainText("Latest name");
  await expect(page).toHaveURL(new RegExp(`compareTo=${second.commit}`));
});

test("a comparison link resolves the named versions again after the branch moves", async ({
  page,
}) => {
  const main = await createProject(page);
  await page.request.post(`/api/worktrees/${main.id}/branches`, {
    data: { name: "feature/moving" },
  });
  const feature = (
    await (await page.request.get("/api/workspace")).json()
  ).worktrees.find((w: any) => w.branch === "feature/moving");
  const compared: string[][] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.endsWith("/git/compare"))
      compared.push([url.searchParams.get("a")!, url.searchParams.get("b")!]);
  });
  await page.goto(
    `/worktrees/${main.id}/flow?compareFrom=working&compareTo=refs/heads/feature/moving`,
  );
  const { bar, changes } = comparison(page);
  await expect(
    bar.getByRole("button", { name: "Before", exact: true }),
  ).toContainText("Working files");
  await expect(
    bar.getByRole("button", { name: "After", exact: true }),
  ).toContainText("feature/moving");
  await expect(changes).toContainText("No differences");
  await change(page, feature.id, (b) => {
    b.flow.nodes[0].label = "Moved feature";
  });
  compared.length = 0;
  await page.reload();
  await expect(changes).toContainText("Moved feature");
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(compared).toEqual([["working", "refs/heads/feature/moving"]]);
  expect(
    await page.evaluate(() => JSON.stringify({ ...sessionStorage })),
  ).not.toMatch(/frozen_|[0-9a-f]{40}/);
});

test("the history of one step lists the saves that changed it and opens each change", async ({
  page,
}) => {
  const main = await createProject(page);
  const renamed = await change(page, main.id, (b) => {
    b.flow.nodes[0].label = "Renamed revenue";
  });
  const unrelated = await change(page, main.id, (b) => {
    b.documentation.project = "Unrelated documentation";
  });
  const filtered = page.waitForResponse(
    (response) =>
      response.url().includes("/git/history?") &&
      new URL(response.url()).searchParams.get("entity") === "node/revenue",
  );
  await page.goto(`/worktrees/${main.id}/history?entity=node/revenue`);
  await filtered;
  await expect(page.locator(".history-filter")).toContainText(
    "History of Renamed revenue",
  );
  const row = (commit: string) =>
    page.locator(".history-row").filter({ hasText: commit.slice(0, 8) });
  await expect(row(renamed.commit)).toContainText("Renamed Renamed revenue");
  await expect(row(unrelated.commit)).toHaveCount(0);
  await row(renamed.commit)
    .getByRole("button", { name: "See changes", exact: true })
    .click();
  await expect(page).toHaveURL(/change=node%2Frevenue/);
  const { details } = comparison(page);
  await expect(details.locator("h2")).toHaveText("Renamed revenue");
  await expect(details.locator(".change-line-values")).toHaveText(
    "Regional revenue → Renamed revenue",
  );
  await page.goBack();
  await page
    .locator(".history-filter")
    .getByRole("button", { name: "All elements" })
    .click();
  await expect(row(unrelated.commit)).toBeVisible();
});

test("closing the dialog during an action neither navigates nor closes the next dialog", async ({
  page,
}) => {
  const main = await createProject(page);
  await page.request.post(`/api/worktrees/${main.id}/branches`, {
    data: { name: "feature/late" },
  });
  let hold = false;
  let release = () => {};
  const released = new Promise<void>((resolve) => (release = resolve));
  let started = () => {};
  const holding = new Promise<void>((resolve) => (started = resolve));
  await page.route(
    `**/api/worktrees/${main.id}/git/branches`,
    async (route) => {
      if (!hold) return route.continue();
      hold = false;
      started();
      await released;
      await route.continue().catch(() => {});
    },
  );
  const dialog = await openGit(page, "Branches");
  hold = true;
  await dialog
    .locator(".git-commit")
    .filter({ hasText: "feature/late" })
    .getByRole("button", { name: "Open isolated worktree", exact: true })
    .click();
  await holding;
  const aborted = page.waitForEvent("requestfailed", (request) =>
    request.url().endsWith(`/worktrees/${main.id}/git/branches`),
  );
  await page.keyboard.press("Escape");
  await aborted;
  await expect(dialog).toBeHidden();
  await page.getByTitle("New working branch", { exact: true }).click();
  const next = page.getByRole("dialog", { name: "New working branch" });
  await expect(next).toBeVisible();
  release();
  // The closed dialog aborts its refresh; releasing the held route must not affect its successor.
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 500)));
  await expect(next).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/worktrees/${main.id}/history`));
});

test("the branches tab creates branches with the shared branch dialog", async ({
  page,
}) => {
  const main = await createProject(page);
  await page.getByRole("link", { name: "History", exact: true }).click();
  await page
    .getByRole("button", { name: "Branches & synchronization", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Project Git workspace" });
  const close = dialog.getByRole("button", { name: "Close", exact: true });
  await expect(close).toBeFocused();
  await close.focus();
  await page.keyboard.press("Shift+Tab");
  await expect(
    dialog.getByRole("button", { name: "New working branch", exact: true }),
  ).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(close).toBeFocused();
  await dialog
    .getByRole("button", { name: "New working branch", exact: true })
    .click();
  await expect(dialog).toBeHidden();
  const create = page.getByRole("dialog", { name: "New working branch" });
  const name = create.getByLabel("Branch name", { exact: true });
  await expect(name).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(create).toBeHidden();
  const opener = page.getByRole("button", {
    name: "Branches & synchronization",
    exact: true,
  });
  await expect(opener).toBeFocused();
  await openGit(page, "Branches");
  await dialog
    .getByRole("button", { name: "New working branch", exact: true })
    .click();
  await name.fill("experiment/");
  await create.getByRole("button", { name: "Create", exact: true }).click();
  await expect(create.getByRole("alert")).toHaveText(
    en.error_invalid_branch_name,
  );
  await name.fill("experiment/from-git");
  await create.getByRole("button", { name: "Create", exact: true }).click();
  await expect(create).toBeHidden();
  await expect(toast(page, en.branchCreated)).toBeVisible();
  const workspace = await (await page.request.get("/api/workspace")).json();
  const branch = workspace.worktrees.find(
    (w: any) =>
      w.project === main.project && w.branch === "experiment/from-git",
  );
  expect(branch).toBeTruthy();
  await expect(page).toHaveURL(new RegExp(`/worktrees/${branch.id}/history`));
});

test("the synchronization button reports a failed status check and retries it", async ({
  page,
}) => {
  await page.route("**/git/remote", (route) =>
    route.fulfill({
      status: 503,
      json: { error: "Remote status temporarily unavailable" },
    }),
  );
  await createProject(page);
  // The dialog opened below has a tab with the same name.
  const button = page.locator(".git-status-button");
  await expect(button).toHaveAttribute(
    "title",
    /Status unavailable: Remote status temporarily unavailable/,
  );
  await page.unroute("**/git/remote");
  await button.click();
  await expect(button).toBeHidden();
  await expect(
    page.getByRole("dialog", { name: "Project Git workspace" }),
  ).toBeVisible();
});

test("normal node code has a readable SQL diff in the comparison", async ({
  page,
}) => {
  const tree = await createProject(page);
  await change(page, tree.id, (bundle) => {
    bundle.node_sql = { "nodes/revenue.sql": bundle.templates.query };
    bundle.flow.nodes[0].origin = "query";
    delete bundle.flow.nodes[0].template;
  });
  const after = await change(page, tree.id, (bundle) => {
    bundle.node_sql["nodes/revenue.sql"] = bundle.node_sql[
      "nodes/revenue.sql"
    ].replace("AS revenue", "+ 1 AS revenue");
  });
  const { changes, details } = await seeChanges(page, after.commit);
  await changes
    .locator(".change-item")
    .filter({ hasText: "Regional revenue" })
    .click();
  await expect(details.locator(".comparison-lines")).toHaveText("SQL query");
  await details
    .getByRole("button", { name: "Show the code difference" })
    .click();
  await expect(details.locator(".monaco-diff-editor")).toBeVisible();
  await expect(
    details.locator(".monaco-diff-editor .editor.modified"),
  ).toContainText(/\+\s*1\s+AS\s+revenue/);
});
