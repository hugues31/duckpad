import { test, expect, type Page } from "@playwright/test";
import { openInstanceSettings } from "./helpers";

async function login(
  page: Page,
  username = "admin",
  password = "duckpad-browser-test",
) {
  await page.goto("/");
  await page.getByLabel("Username", { exact: true }).fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(
    page.getByRole("navigation", { name: "Workspace", exact: true }),
  ).toBeVisible();
}

test("manage instance accounts, project users and live reader access", async ({
  page,
  browser,
}) => {
  await login(page);
  const username = `reader-${Date.now()}`;
  await openInstanceSettings(page, "Users and permissions");
  await expect(
    page.getByRole("heading", { name: "Users", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Add user", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Username", { exact: true }).fill(username);
  await dialog
    .getByLabel("New password", { exact: true })
    .fill("reader-browser-password");
  await dialog.getByRole("button", { name: "Create", exact: true }).click();
  const row = page.getByRole("row").filter({ hasText: username });
  await expect(row).toContainText("Active");
  const users = await (await page.request.get("/api/users")).json();
  const reader = users.find(
    (u: { username: string }) => u.username === username,
  );
  const worktree = await (
    await page.request.post("/api/projects", {
      data: { name: "Shared access test" },
    })
  ).json();
  await page.goto(`/worktrees/${worktree.id}/flow`);
  await page
    .getByRole("link", { name: "Project settings", exact: true })
    .click();
  await page.getByLabel("User", { exact: true }).selectOption(reader.id);
  await page.getByLabel("Project role", { exact: true }).selectOption("reader");
  await page.getByRole("button", { name: "Add user", exact: true }).click();
  await expect(
    page.getByRole("row").filter({ hasText: username }),
  ).toBeVisible();
  const remotePath = `/api/worktrees/${worktree.id}/git/remote`;
  const { config_revision } = await (await page.request.get(remotePath)).json();
  const configured = await page.request.put(remotePath, {
    data: {
      url: "https://example.invalid/e2e/shared.git",
      remote_branch: "main",
      config_revision,
    },
  });
  expect(configured.ok()).toBeTruthy();
  const readerContext = await browser.newContext();
  const readerPage = await readerContext.newPage();
  await login(readerPage, username, "reader-browser-password");
  await expect(
    readerPage.getByRole("link", { name: "Instance settings", exact: true }),
  ).toHaveCount(0);
  await readerPage
    .getByRole("link", {
      name: "Open project: Shared access test",
      exact: true,
    })
    .click();
  await expect(
    readerPage.getByRole("button", { name: "Run", exact: true }),
  ).toBeDisabled();
  await expect(
    readerPage.getByRole("button", { name: "New working branch", exact: true }),
  ).toBeDisabled();
  await expect(readerPage.locator(".palette-item").first()).toHaveAttribute(
    "draggable",
    "false",
  );
  await readerPage.locator(".palette-item").first().click();
  await expect(readerPage.locator(".palette-details")).toBeVisible();
  await expect(
    readerPage.getByRole("button", { name: "Add to canvas", exact: true }),
  ).toHaveCount(0);
  for (const name of [
    "New SQL template",
    "New Python template",
    "Import from a project",
  ]) {
    await expect(
      readerPage.getByRole("button", { name, exact: true }),
    ).toBeDisabled();
  }
  await readerPage
    .getByRole("link", { name: "Documentation", exact: true })
    .click();
  const documentation = readerPage.locator(".documentation-page");
  await expect(
    documentation.getByRole("heading", { name: "Overview", exact: true }),
  ).toBeVisible();
  await expect(
    documentation.getByRole("button", { name: "Edit overview", exact: true }),
  ).toHaveCount(0);
  // Readers can export the document.
  await expect(
    documentation.getByRole("button", { name: "Export PDF", exact: true }),
  ).toBeVisible();
  await expect(documentation.locator("textarea")).toHaveCount(0);
  await expect(
    documentation.getByRole("button", { name: "Save changes", exact: true }),
  ).toHaveCount(0);
  await readerPage.getByRole("link", { name: "Code", exact: true }).click();
  const files = readerPage.getByRole("region", { name: "Code", exact: true });
  await expect(
    files.getByRole("button", { name: "Save changes", exact: true }),
  ).toBeDisabled();
  await expect(files.locator(".monaco-editor")).toBeVisible();
  await expect(
    files.getByRole("button", { name: "Download project ZIP", exact: true }),
  ).toBeEnabled();
  await expect(
    files.getByRole("link", { name: "Open in VS Code" }),
  ).toHaveAttribute(
    "href",
    "vscode://vscode.git/clone?url=https%3A%2F%2Fexample.invalid%2Fe2e%2Fshared.git",
  );
  await readerPage.getByRole("link", { name: "Flow", exact: true }).click();
  await page
    .getByLabel(`Project role · ${username}`, { exact: true })
    .selectOption("editor");
  await expect(
    readerPage.getByRole("button", { name: "Run", exact: true }),
  ).toBeEnabled();
  await page
    .getByRole("row")
    .filter({ hasText: username })
    .getByRole("button", { name: "Remove access" })
    .click();
  await dialog.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(
    readerPage.getByRole("heading", {
      name: "Page unavailable",
      exact: true,
    }),
  ).toBeVisible();
  await openInstanceSettings(page, "Users and permissions");
  await row.getByRole("button", { name: "Deactivate", exact: true }).click();
  await dialog.getByRole("button", { name: "Deactivate", exact: true }).click();
  await expect(row).toContainText("Inactive");
  await expect(
    readerPage.getByRole("button", { name: "Sign in", exact: true }),
  ).toBeVisible({ timeout: 15000 });
  await readerContext.close();
});

test("last administrator protection is visible in the management screen", async ({
  page,
}) => {
  await login(page);
  await openInstanceSettings(page, "Users and permissions");
  await page
    .getByLabel("Instance role · admin", { exact: true })
    .selectOption("member");
  await expect(page.getByRole("alert")).toContainText(
    "Keep at least one active instance administrator",
  );
  await expect(
    page.getByLabel("Instance role · admin", { exact: true }),
  ).toHaveValue("admin");
});
