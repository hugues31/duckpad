import { readFileSync } from "node:fs";
import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { signIn, toast } from "./helpers";
import type { Bundle } from "../src/types";

test.setTimeout(120000);

const EMAIL = "ada@example.test";
const READER = { username: "catalog_reader", password: "catalog-reader-1" };
const ORDER_MARGIN = `-- @label Order margin
-- @output result
SELECT printf('O%05d', i) AS order_id, printf('C%03d', i % 200) AS customer_id,
       DATE '2026-01-01' + (i % 350)::INTEGER AS order_date, ['Web', 'Retail', 'Partner'][1 + i % 3] AS channel,
       (20 + i % 180)::DECIMAL(12, 2) AS amount, (10 + i % 90)::DECIMAL(38, 2) AS cost,
       (20 + i % 180 - 10 - i % 90)::DECIMAL(38, 2) AS margin, '${EMAIL}' AS email
FROM range(1, 3201) t(i);
-- @test order_id_unique
SELECT order_id FROM {{ result }} GROUP BY order_id HAVING COUNT(*) > 1;
-- @test amount_positive
SELECT * FROM {{ result }} WHERE amount <= 0;
`;
const COLUMNS = {
  order_id: "Unique order identifier.",
  customer_id: "Identifier of the customer who placed the order.",
  order_date: "Date the order was placed.",
  channel: "Sales channel used for the order. Values: Web, Retail, Partner.",
  amount: "Gross order amount in EUR, VAT excluded.",
  cost: "Cost of the products of the order, from quantities and unit costs.",
  margin: "Amount minus cost.",
};

async function save(
  page: Page,
  worktree: string,
  change: (bundle: Bundle) => void,
) {
  const endpoint = `/api/worktrees/${worktree}`;
  const { bundle, revision } = await (await page.request.get(endpoint)).json();
  change(bundle);
  const saved = await page.request.put(endpoint, {
    data: { bundle, revision },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
}

async function shot(page: Page, name: string) {
  const directory = process.env.DUCKPAD_VISUAL_SHOT_DIR;
  if (directory)
    await page.screenshot({ path: path.join(directory, `${name}.png`) });
}

async function accessible(page: Page, selector: string) {
  const report = await new AxeBuilder({ page })
    .include(selector)
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  expect(report.violations).toEqual([]);
}

test("an output of main is published, updated by a prod run and read by people outside its project", async ({
  page,
  browser,
  baseURL,
}) => {
  await signIn(page);
  const { id, project } = await (
    await page.request.post("/api/projects", {
      data: { name: "Customer margin" },
    })
  ).json();
  await save(page, id, (bundle) => {
    bundle.templates.order_margin = ORDER_MARGIN;
    bundle.flow.nodes = [
      {
        id: "margin",
        template: "order_margin",
        params: {},
        position: { x: 80, y: 80 },
      },
    ];
    bundle.flow.edges = [];
    bundle.documentation = {
      ...bundle.documentation,
      columns: { "margin:result": COLUMNS },
    };
  });
  const reader = await browser.newContext({ baseURL });
  try {
    // Publish before any run: the dataset waits for its first data.
    await page.goto(`/worktrees/${id}/flow?environment=prod&node=margin`);
    const results = page.locator("#data-preview");
    const runNode = results
      .locator(".results-actions")
      .getByRole("button", { name: "Run node", exact: true });
    await runNode.click();
    const confirmation = page.getByRole("dialog", {
      name: "Confirm execution",
    });
    // Nothing is published yet, so nothing is named.
    await expect(confirmation).toBeVisible();
    await expect(confirmation.locator(".replaced-datasets")).toHaveCount(0);
    await confirmation.getByRole("button", { name: "Cancel" }).click();

    await results.getByRole("button", { name: "Publish" }).click();
    const dialog = page.getByRole("dialog", { name: "Publish Order margin" });
    await expect(dialog.getByLabel("Name")).toBeFocused();
    await expect(dialog.locator("code").first()).toHaveText("order_margin");
    await expect(dialog).toContainText(
      "Updated by successful prod runs of main and its Jobs.",
    );
    await expect(dialog).toContainText("The dataset has no description");
    await expect(dialog).toContainText("7 of 8 columns are described");
    await expect(dialog).toContainText("No prod run of main yet");
    await dialog
      .getByLabel("Description")
      .fill(
        "Paid orders with their product cost and margin. One row per order.",
      );
    await dialog.getByRole("checkbox", { name: /^email/ }).uncheck();
    await expect(dialog).toContainText("7 of 7 columns are described");
    await expect(dialog).toContainText("The dataset has a description");
    await accessible(page, '[role="dialog"]');
    await shot(page, "publish");
    await dialog.getByRole("button", { name: "Publish", exact: true }).click();
    await expect(toast(page, "Order margin is published")).toContainText(
      "Waiting for the next prod run",
    );

    // The confirmation names what the run replaces; the header carries the badge.
    await runNode.click();
    await expect(confirmation.locator(".replaced-datasets")).toContainText(
      "Order margin",
    );
    await shot(page, "confirm");
    await confirmation.getByRole("button", { name: "Confirm and run" }).click();
    await expect(results.getByText("3,200 rows · 8 columns")).toBeVisible({
      timeout: 30000,
    });
    await results.getByRole("tab", { name: "Log" }).click();
    await expect(results).toContainText("Updated the published dataset");
    await shot(page, "results");
    await results.getByRole("link", { name: "Published" }).click();

    // Its page: what it means, how fresh it is, its data and nothing about the e-mail.
    const detail = page.locator(".published-dataset");
    await expect(
      detail.getByRole("heading", { name: "Order margin" }),
    ).toBeVisible();
    await expect(detail).toContainText("Updated today at");
    await expect(detail).toContainText("2 of 2 tests pass");
    await expect(detail).toContainText("3,200 rows · 7 columns");
    await expect(detail.locator(".published-data")).toContainText("O00001");
    await expect(detail).not.toContainText(EMAIL);
    await expect(detail).not.toContainText("email");
    await accessible(page, ".catalog-page");
    await shot(page, "dataset");
    await page.locator(".published-section").last().scrollIntoViewIfNeeded();
    await shot(page, "dataset-end");
    await detail
      .locator(".published-data")
      .getByRole("button", { name: "Next" })
      .click();
    await expect(detail.locator(".published-data")).toContainText("O00101");
    await detail.getByRole("button", { name: "Export" }).click();
    const downloading = page.waitForEvent("download");
    await page.getByRole("menuitem", { name: "CSV" }).click();
    const download = await downloading;
    expect(download.suggestedFilename()).toBe("order_margin.csv");
    const csv = readFileSync(await download.path(), "utf8");
    expect(csv.split("\n")[0].trim()).toBe(Object.keys(COLUMNS).join(","));
    expect(csv).not.toContain(EMAIL);

    // An account outside the project sees it only once it is open to everyone.
    expect(
      (await page.request.post("/api/users", { data: READER })).ok(),
    ).toBeTruthy();
    const outside = await reader.newPage();
    expect(
      (
        await outside.request.post("/api/login", {
          data: READER,
          headers: { Origin: baseURL! },
        })
      ).ok(),
    ).toBeTruthy();
    await outside.goto("/catalog?dataset=order_margin");
    await expect(outside.getByRole("alert")).toContainText(
      "This dataset is not published, or you cannot read it.",
    );
    await detail.getByRole("button", { name: "Publication" }).click();
    const settings = page.getByRole("dialog", {
      name: "Publication of Order margin",
    });
    await settings.getByLabel("Access").selectOption("everyone");
    await shot(page, "settings");
    await settings.getByRole("button", { name: "Save changes" }).click();
    await expect(settings).toBeHidden();
    await expect(detail).toContainText("Everyone on this instance");
    await outside.reload();
    const seen = outside.locator(".published-dataset");
    await expect(seen.locator(".published-data")).toContainText("O00001");
    await expect(seen.getByRole("link")).toHaveCount(0);
    await expect(outside.locator(".catalog-page")).not.toContainText(
      "Customer margin",
    );
    expect((await outside.request.get(`/api/worktrees/${id}`)).status()).toBe(
      404,
    );
    await outside.setViewportSize({ width: 320, height: 640 });
    expect(
      await outside.evaluate(
        () =>
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      ),
    ).toBeLessThanOrEqual(0);
    await shot(outside, "dataset-320");

    // An output that exists only on a branch explains how to publish it.
    const branch = await (
      await page.request.post(`/api/worktrees/${id}/branches`, {
        data: { name: "draft" },
      })
    ).json();
    await save(page, branch.id, (bundle) => {
      bundle.flow.nodes.push({
        ...bundle.flow.nodes[0],
        id: "draft",
        label: "Draft",
        position: { x: 400, y: 80 },
      });
    });
    await page.goto(`/worktrees/${branch.id}/flow?environment=prod&node=draft`);
    await results.getByRole("button", { name: "Publish" }).click();
    await expect(
      page.getByRole("dialog", { name: "Publish Draft" }),
    ).toContainText("Merge its branch into main, then publish it.");
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Close" })
      .last()
      .click();

    // Deleting the published output warns, and its dataset keeps the last copy.
    await page.goto(`/worktrees/${id}/flow?environment=prod&node=margin`);
    await expect(
      results.getByRole("link", { name: "Published" }),
    ).toBeVisible();
    await page.locator('.react-flow__node[data-id="margin"]').click();
    await page.keyboard.press("Delete");
    await expect(
      toast(page, "The published dataset Order margin loses its output"),
    ).toContainText("Readers keep the last copy");
    await page.goto("/catalog?dataset=order_margin");
    await expect(detail).toContainText("This output no longer exists on main.");
    await expect(detail.locator(".published-data")).toContainText("O00001");
    await detail.getByRole("button", { name: "Publication" }).click();
    await settings.getByRole("button", { name: "Unpublish" }).click();
    await page
      .getByRole("dialog", { name: "Unpublish Order margin?" })
      .getByRole("button", { name: "Unpublish" })
      .click();
    await expect(
      toast(page, "Order margin is no longer published"),
    ).toBeVisible();
    // The page leaves the dataset instead of reporting it as missing.
    await expect(page).not.toHaveURL(/dataset=/);
    await expect(page.getByRole("alert")).toHaveCount(0);
  } finally {
    await reader.close();
    await page.request.delete(`/api/projects/${project}`);
  }
});
