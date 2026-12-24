import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { signIn, toast } from "./helpers";
import type { Bundle } from "../src/types";

test.setTimeout(90000);

const TEMPLATES = {
  sales_margin: `-- @label Sales margin
-- @output result
SELECT i AS order_id, 'C' || (i % 40) AS client_id, DATE '2026-01-01' + (i % 350)::INTEGER AS order_date,
       (20 + i % 180)::DECIMAL(12, 2) AS amount, (5 + i % 15)::DECIMAL(12, 2) AS margin
FROM range(1, 801) t(i);
-- @test order_id_unique
SELECT order_id FROM {{ result }} GROUP BY order_id HAVING COUNT(*) > 1;
`,
  clients: `-- @label Clients
-- @output result
SELECT 'C' || i AS client_id, ['Business', 'Consumer'][1 + i % 2] AS segment FROM range(0, 40) t(i);
`,
  shop_visits: `-- @label Shop visits
-- @output result
SELECT 'C' || (i % 40) AS client_id, i AS visit FROM range(0, 90) t(i);
`,
  by_month: `-- @label Margin by month
-- @input rows
-- @output result
SELECT date_trunc('month', order_date) AS month, SUM(amount) AS revenue, SUM(margin) / SUM(amount) AS margin_rate
FROM {{ rows }} GROUP BY month;
`,
};

async function change(
  page: Page,
  worktree: string,
  edit: (bundle: Bundle) => void,
) {
  const endpoint = `/api/worktrees/${worktree}`;
  const { bundle, revision } = await (await page.request.get(endpoint)).json();
  edit(bundle);
  const saved = await page.request.put(endpoint, {
    data: { bundle, revision },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
}

/** A project whose main branch ran in prod, with two published datasets beside its sales. */
async function project(page: Page) {
  await signIn(page);
  const { id, project } = await (
    await page.request.post("/api/projects", { data: { name: "Sales margin" } })
  ).json();
  await change(page, id, (bundle) => {
    Object.assign(bundle.templates, TEMPLATES);
    bundle.flow.nodes = Object.keys(TEMPLATES).map((name, index) => ({
      id: name,
      template: name,
      params: {},
      position: { x: name === "by_month" ? 400 : 0, y: (index % 3) * 170 },
    }));
    bundle.flow.edges = [
      {
        id: "sales",
        source: "sales_margin",
        target: "by_month",
        source_handle: "result",
        target_handle: "rows",
      },
    ];
  });
  const run = await (
    await page.request.post(`/api/worktrees/${id}/runs`, {
      data: { environment: "prod", confirmed: true },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
      { timeout: 60000 },
    )
    .toBe("success");
  const publish = async (
    dataset: string,
    name: string,
    columns: string[],
    node = dataset,
  ) => {
    const answer = await page.request.post(
      `/api/projects/${project}/published-datasets`,
      { data: { id: dataset, name, node, shown: columns, hidden: [] } },
    );
    expect(answer.ok(), await answer.text()).toBeTruthy();
  };
  await publish("clients", "Clients", ["client_id", "segment"]);
  await publish("shop_visits", "Shop visits", ["client_id", "visit"]);
  return { id, project, publish };
}

async function semantics(page: Page, worktree: string) {
  const { bundle } = await (
    await page.request.get(`/api/worktrees/${worktree}`)
  ).json();
  return bundle.semantics?.["sales_margin:result"];
}

async function checked(page: Page, name: string, selector: string) {
  const directory = process.env.DUCKPAD_VISUAL_SHOT_DIR;
  if (directory)
    await page.screenshot({ path: path.join(directory, `${name}.png`) });
  const report = await new AxeBuilder({ page })
    .include(selector)
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  expect(report.violations).toEqual([]);
}

test("a published output gets its measures and relationships, which its catalog page shows", async ({
  page,
}) => {
  const created = await project(page);
  try {
    const { id } = created;
    await page.goto(`/worktrees/${id}/flow?environment=prod&node=sales_margin`);
    const results = page.locator("#data-preview");
    await expect(results.getByRole("tab", { name: "Tests" })).toBeVisible();
    await expect(results.getByRole("tab", { name: "Semantics" })).toHaveCount(
      0,
    );

    // The checklist counts what the flow suggests, and offers to look at it after publishing.
    await results.getByRole("button", { name: "Publish" }).click();
    const publication = page.getByRole("dialog", {
      name: "Publish Sales margin",
    });
    await expect(publication).toContainText(
      "No measure yet · 2 suggested from Margin by month",
    );
    await publication
      .getByRole("button", { name: "Review after publishing" })
      .click();
    await publication
      .getByRole("button", { name: "Publish", exact: true })
      .click();
    await toast(page, "Sales margin is published")
      .getByRole("button", { name: "Close" })
      .click();
    await expect(
      results.getByRole("tab", { name: "Semantics" }),
    ).toHaveAttribute("aria-selected", "true");
    await results.getByRole("button", { name: "Maximize" }).click();

    // A suggestion is accepted or dismissed for good.
    await results.getByRole("button", { name: "Accept: margin_rate" }).click();
    await expect(
      results.getByRole("rowheader", { name: "margin_rate" }),
    ).toBeVisible();
    await results.getByRole("button", { name: "Dismiss: revenue" }).click();
    await expect(
      results.getByRole("button", { name: "Dismiss: revenue" }),
    ).toHaveCount(0);
    await results.getByRole("button", { name: "Accept: order_id" }).click();
    await expect(results.getByText("unique, tested")).toBeVisible();
    await expect
      .poll(() => semantics(page, id))
      .toEqual({
        measures: [
          { name: "margin_rate", formula: "SUM(margin) / SUM(amount)" },
        ],
        grain: ["order_id"],
        dismissed: [expect.stringContaining("SUM(amount)")],
      });

    // A formula is checked while it is typed, and its value read on demand.
    await results.getByRole("button", { name: "Add measure" }).click();
    const measure = page.getByRole("dialog", { name: "Add measure" });
    await measure.getByRole("textbox", { name: /^Name/ }).fill("basket");
    const formula = measure.getByRole("textbox", { name: "Formula" });
    await formula.fill("SUM(amount) / COUNT(DISTINCT client)");
    await expect(measure).toContainText("This dataset has no column client.");
    await formula.fill("SUM(amount) / COUNT(DISTINCT client_id)");
    await expect(measure).toContainText("Reads amount, client_id");
    await measure
      .getByRole("button", { name: "Compute on the published data" })
      .click();
    await expect(measure.locator(".semantics-value")).toContainText("2,092");
    await checked(page, "measure", ".modal");
    await measure.getByRole("button", { name: "Add", exact: true }).click();
    await expect(
      results.getByRole("rowheader", { name: "basket" }),
    ).toBeVisible();

    // A relationship never repeats rows.
    await results.getByRole("button", { name: "Add relationship" }).click();
    const relationship = page.getByRole("dialog", { name: "Add relationship" });
    const target = relationship.getByRole("combobox", {
      name: /^Published dataset/,
    });
    await target.selectOption({ label: "Shop visits" });
    const add = relationship.getByRole("button", { name: "Add", exact: true });
    await add.click();
    await expect(relationship.getByRole("alert")).toContainText(
      "Shop visits has several rows for 40 values of client_id",
    );
    await target.selectOption({ label: "Clients" });
    await add.click();
    await expect(relationship).toHaveCount(0);
    // Checking the relationship counted its rows; later, they are counted on demand.
    await expect(results).toContainText("800 of 800 rows match");
    await checked(page, "semantics", ".semantics-tab");

    await page.reload();
    await results.getByRole("tab", { name: "Semantics" }).click();
    await expect(
      results.getByRole("rowheader", { name: "basket" }),
    ).toBeVisible();
    await expect(
      results.getByRole("button", { name: "Dismiss: revenue" }),
    ).toHaveCount(0);
    await results.getByRole("button", { name: "Count matching rows" }).click();
    await expect(results).toContainText("800 of 800 rows match");

    await results.getByRole("link", { name: "Open in catalog" }).click();
    await expect(page.getByRole("heading", { name: "Measures" })).toBeVisible();
    await expect(
      page.getByRole("rowheader", { name: "margin_rate" }),
    ).toBeVisible();
    await expect(page.getByText("SUM(margin) / SUM(amount)")).toBeVisible();
  } finally {
    await page.request.delete(`/api/projects/${created.project}`);
  }
});

test("a question asked on a dataset is verified, then replayed after each update", async ({
  page,
}) => {
  const created = await project(page);
  const { id } = created;
  const assistant = (enabled: boolean) =>
    page.request.put("/api/assistant/settings", {
      data: enabled
        ? {
            enabled,
            providers: [
              {
                id: "primary",
                kind: "deepseek",
                api_key: "browser-test-key",
                models: ["test"],
              },
            ],
            default_provider: "primary",
            default_model: "test",
          }
        : { enabled, providers: [] },
    });
  try {
    await change(page, id, (bundle) => {
      bundle.semantics = {
        "sales_margin:result": {
          measures: [
            { name: "margin_rate", formula: "SUM(margin) / SUM(amount)" },
            { name: "revenue", formula: "SUM(amount)" },
          ],
          relationships: [
            {
              name: "clients",
              dataset: "clients",
              columns: { client_id: "client_id" },
            },
          ],
          date: "order_date",
        },
      };
    });
    await created.publish("sales_margin", "Sales margin", [
      "order_id",
      "client_id",
      "order_date",
      "amount",
      "margin",
    ]);
    await page.goto("/catalog?dataset=sales_margin");
    const panel = page.getByRole("complementary", { name: "Try a question" });
    await expect(panel).toContainText("Questions need an AI provider");
    await expect(
      panel.getByRole("link", { name: "Open the assistant settings" }),
    ).toHaveAttribute("href", "/instance-settings/assistant");

    expect((await assistant(true)).ok()).toBeTruthy();
    await page.goto("/catalog?dataset=sales_margin&question=");
    const field = panel.getByRole("textbox", { name: "Try a question" });
    await expect(field).toBeFocused();
    await field.fill("How many sales are there?");
    await field.press("Enter");
    await expect(panel).toContainText("Free SQL written by the model");
    await expect(panel.getByRole("cell", { name: "800" })).toBeVisible();

    const question = "Margin rate by segment in Q3 2026?";
    // As the page of another dataset sends it here.
    await page.goto(
      `/catalog?${new URLSearchParams({ dataset: "sales_margin", question })}`,
    );
    await expect(field).toHaveValue(question);
    await panel.getByRole("button", { name: "Ask" }).click();
    await expect(panel.getByRole("table")).toContainText("segmentmargin_rate");
    await expect(panel).toContainText(
      "segment of Clients, joined on client_id",
    );
    await expect(panel).toContainText("order_date from Jul 1 to Sep 30, 2026");
    await panel.getByRole("button", { name: "View SQL" }).click();
    await expect(panel.locator(".answer-sql")).toContainText("LEFT JOIN");
    await checked(page, "question", ".question-panel");

    await panel
      .getByRole("button", { name: "Save as verified question" })
      .click();
    const dialog = page.getByRole("dialog", {
      name: "Save as verified question",
    });
    await dialog.getByRole("checkbox", { name: /period is over/ }).check();
    await checked(page, "question-save", ".modal");
    await dialog.getByRole("button", { name: "Save changes" }).click();
    const line = panel.getByRole("button", { name: question });
    await expect(line).toContainText("still gives the same answer");
    // The file holds the question and its query, never its answer.
    const [saved] = (await semantics(page, id)).questions;
    expect(saved).toMatchObject({
      question,
      query: {
        measures: ["margin_rate", "revenue"],
        group_by: ["clients.segment"],
      },
      author: "admin",
      closed: true,
    });
    expect(Object.keys(saved)).not.toContain("answer");

    // The next update changes the answer of a period that is over.
    await change(page, id, (bundle) => {
      bundle.templates.sales_margin = TEMPLATES.sales_margin.replace(
        "(5 + i % 15)",
        "(6 + i % 15)",
      );
    });
    const run = await page.request.post(`/api/worktrees/${id}/runs`, {
      data: { environment: "prod", confirmed: true },
    });
    expect(run.ok(), await run.text()).toBeTruthy();
    const { id: launched } = await run.json();
    await expect
      .poll(
        async () =>
          (await (await page.request.get(`/api/runs/${launched}`)).json())
            .status,
        { timeout: 60000 },
      )
      .toBe("success");
    await page.goto(`/worktrees/${id}/flow?environment=prod&node=sales_margin`);
    const results = page.locator("#data-preview");
    await results.getByRole("tab", { name: "Semantics" }).click();
    await results.getByRole("button", { name: "Maximize" }).click();
    const listed = results.getByRole("link", { name: question });
    await expect(listed).toContainText("the answer changed");
    await checked(page, "question-tab", ".semantics-tab");
    await listed.click();
    await expect(line).toHaveAttribute("aria-expanded", "true");
    await expect(panel.getByRole("table")).toHaveCount(2);
    await checked(page, "question-changed", ".question-panel");
    await panel.getByRole("button", { name: "Accept the new answer" }).click();
    await expect(line).toContainText("still gives the same answer");
    await expect(panel.getByRole("table")).toHaveCount(1);
  } finally {
    // Later specs share the server: an enabled assistant adds buttons to their screens.
    await assistant(false);
    await page.request.delete(`/api/projects/${created.project}`);
  }
});

test("a merge shows a conflict on a measure and what to check on a published dataset", async ({
  page,
}) => {
  const created = await project(page);
  try {
    const { id } = created;
    const measure = (name: string, formula: string) => ({ name, formula });
    const define = (revenue: string, rate: string) => (bundle: Bundle) => {
      bundle.semantics = {
        "sales_margin:result": {
          measures: [
            measure("revenue", revenue),
            measure("margin_rate", rate),
            measure("orders", "COUNT(*)"),
          ],
        },
      };
    };
    const rate = "SUM(margin) / SUM(amount)";
    await change(page, id, define("SUM(amount)", rate));
    await created.publish("sales_margin", "Sales margin", [
      "order_id",
      "client_id",
      "order_date",
      "amount",
      "margin",
    ]);
    const branch = await (
      await page.request.post(`/api/worktrees/${id}/branches`, {
        data: { name: "net-margin" },
      })
    ).json();
    await change(page, branch.id, (bundle) => {
      define("SUM(amount) - 1", rate)(bundle);
      bundle.templates.sales_margin = TEMPLATES.sales_margin.replace(
        "AS margin\n",
        "AS net_margin\n",
      );
      delete bundle.templates.by_month;
      bundle.flow.nodes = bundle.flow.nodes.filter((n) => n.id !== "by_month");
      bundle.flow.edges = [];
    });
    // Another measure changes on main: only the one changed on both sides is a conflict.
    await change(page, id, (bundle) => {
      define("SUM(amount) + 1", rate)(bundle);
    });
    await page.goto(`/worktrees/${branch.id}/flow`);
    await page
      .getByRole("button", { name: "Compare & merge", exact: true })
      .click();
    const conflict = page.getByRole("group", {
      name: "Sales margin · Measures · revenue",
    });
    await expect(conflict.locator(".conflict-value")).toHaveText([
      "SUM(amount) + 1",
      "SUM(amount) - 1",
      "SUM(amount)",
    ]);
    await conflict
      .getByRole("radio", { name: /^Take net-margin/ })
      .check({ force: true });
    const reminders = page.locator(".published-reminders");
    await expect(reminders.getByRole("listitem")).toHaveText([
      "The measure margin_rate reads margin, which this merge removes.",
      "New columns stay out of the catalog until someone shows them: net_margin.",
    ]);
    await checked(page, "merge", ".published-reminders");
    await page.getByRole("button", { name: "Merge into main" }).click();
    await expect
      .poll(async () => (await semantics(page, id)).measures[0].formula)
      .toBe("SUM(amount) - 1");
  } finally {
    await page.request.delete(`/api/projects/${created.project}`);
  }
});
