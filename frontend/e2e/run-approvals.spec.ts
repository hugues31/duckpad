import { expect, test, type Page } from "@playwright/test";
import en from "../src/locales/en.json" with { type: "json" };
import { openUserSettings, signIn, submitLogin } from "./helpers";

/** Create a token limited to the agent API in the user settings, and return it. */
async function createAgentToken(page: Page, name: string) {
  await openUserSettings(page, en.apiTokens);
  const section = page.getByRole("region", { name: en.apiTokens, exact: true });
  await section.getByLabel(en.apiTokenName, { exact: true }).fill(name);
  await expect(
    section.getByRole("radio", { name: en.apiTokenScopeFull, exact: true }),
  ).toBeChecked();
  await section
    .getByRole("radio", { name: en.apiTokenScopeAgent, exact: true })
    .check();
  await section
    .getByRole("button", { name: en.createApiToken, exact: true })
    .click();
  const token = await section
    .getByLabel(en.apiTokenSecret, { exact: true })
    .inputValue();
  await expect(
    section.getByRole("row").filter({ hasText: name }),
  ).toContainText(en.apiTokenScopeAgent);
  // The next token is a full one again unless asked otherwise.
  await expect(
    section.getByRole("radio", { name: en.apiTokenScopeFull, exact: true }),
  ).toBeChecked();
  return token;
}

/** Call the agent tools on a branch with a token, as an external agent does. */
function agent(page: Page, token: string, worktree: string) {
  const headers = { Authorization: `Bearer ${token}`, Cookie: "" };
  const call = async (tool: string, data: object = {}) =>
    (
      await page.request.post(`/api/agent/tools/${tool}`, {
        headers,
        data: { worktree, ...data },
      })
    ).json();
  const tool = async (name: string, data: object = {}) => {
    const body = await call(name, data);
    expect(body.ok, JSON.stringify(body)).toBe(true);
    return body.result;
  };
  /** Commit a new node on the branch. */
  const addNode = async (id: string) =>
    tool("edit_flow", {
      revision: (await tool("validate_project")).revision,
      nodes: [
        {
          operation: "add",
          id,
          sql: "-- @output result\nSELECT 42 AS value;",
        },
      ],
    });
  return { headers, call, tool, addNode };
}

test("an editor signs in to review the run an agent-only token requests", async ({
  page,
}) => {
  await signIn(page);
  const name = `Review agent ${Date.now()}`;
  const worktree = await (
    await page.request.post("/api/projects", { data: { name } })
  ).json();
  const token = await createAgentToken(page, name);
  const { headers, call, tool, addNode } = agent(page, token, worktree.id);

  // The token works with the agent tools and nowhere else, run launches included.
  for (const [method, path] of [
    ["get", "/api/workspace"],
    ["post", `/api/worktrees/${worktree.id}/runs`],
    ["get", "/api/api-tokens"],
  ] as const) {
    const refused = await page.request[method](path, { headers });
    expect(refused.status(), path).toBe(403);
  }
  await addNode("answer");
  const receipt = await tool("request_run");
  expect(receipt.review_path).toBe(`/run-approvals/${receipt.id}`);
  const early = await call("launch_approved_run", { approval: receipt.id });
  expect(early.error.status).toBe(403);

  // The link that the agent gives opens the request once the person signed in.
  await page.request.post("/api/logout");
  await page.goto(receipt.review_path);
  await submitLogin(page);
  await expect(page).toHaveURL(receipt.review_path);
  await expect(
    page.getByRole("heading", { name: en.runApprovalHeading, exact: true }),
  ).toBeVisible();
  await expect(page).toHaveTitle(`${en.runApproval} · Duckpad`);
  const request = page.getByRole("region", {
    name: en.runApprovalRequest,
    exact: true,
  });
  await expect(request).toContainText(name);
  await expect(request).toContainText(receipt.commit.slice(0, 8));
  await expect(request).toContainText(en.assistantEntireFlow);

  // The top bar announces the request on every page until it is answered.
  await page.goto("/projects");
  const waiting = page.getByRole("button", {
    name: en.runApprovalsWaitingOne,
    exact: true,
  });
  await waiting.click();
  await page.getByRole("menuitem").filter({ hasText: name }).click();
  await expect(page).toHaveURL(receipt.review_path);
  await page
    .getByRole("button", { name: en.runApprovalApprove, exact: true })
    .click();
  const decision = page.locator(".run-approval-decision");
  await expect(decision.getByRole("status")).toContainText(
    en.runApprovalApprovedHint.split(".")[0].replace("{reviewer}", "admin"),
  );
  await expect(waiting).toHaveCount(0);

  // The agent launches the approved run once; the page follows it to the execution.
  const run = await tool("launch_approved_run", { approval: receipt.id });
  await page
    .getByRole("link", { name: en.goToRun, exact: true })
    .click({ timeout: 15000 });
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(run.id);
  await expect(dialog).toContainText(`${en.runRequester}: admin`);
  await expect(dialog).toContainText(`${en.apiTokenName}: ${name}`);
  await expect(dialog).toContainText(`${en.runApprovedBy}: admin`);
  await dialog.getByRole("link", { name: en.runApproval, exact: true }).click();
  await expect(page).toHaveURL(receipt.review_path);
  await expect(decision.getByRole("status")).toContainText(
    en.runApprovalLaunchedHint.replace("{reviewer}", "admin"),
  );
});

test("a request cannot be approved once its branch has changed", async ({
  page,
}) => {
  await signIn(page);
  const name = `Moved agent ${Date.now()}`;
  const worktree = await (
    await page.request.post("/api/projects", { data: { name } })
  ).json();
  const token = await createAgentToken(page, name);
  const { call, tool, addNode } = agent(page, token, worktree.id);
  await addNode("answer");
  const receipt = await tool("request_run");
  await addNode("later");

  await page.goto(receipt.review_path);
  const decision = page.locator(".run-approval-decision");
  await expect(decision.getByRole("alert")).toContainText(en.runApprovalMoved);
  await expect(
    page.getByRole("button", { name: en.runApprovalApprove, exact: true }),
  ).toBeDisabled();
  await page
    .getByRole("button", { name: en.assistantDeclineRun, exact: true })
    .click();
  await expect(decision.getByRole("status")).toContainText(
    en.runApprovalDeclinedHint.replace("{reviewer}", "admin"),
  );
  const refused = await call("launch_approved_run", { approval: receipt.id });
  expect(refused.error.status).toBe(403);
});
