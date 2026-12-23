import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { openInstanceSettings, signIn } from "./helpers";

test.setTimeout(90000);

function createWarehouseDb(dir: string) {
  const dbPath = path.join(dir, "sales_warehouse.duckdb");
  const script = `
import duckdb, sys
con = duckdb.connect(sys.argv[1])
con.execute("CREATE SCHEMA sales")
con.execute("""
    CREATE TABLE sales.orders (
        order_id VARCHAR,
        customer_id VARCHAR,
        order_date DATE,
        status VARCHAR,
        channel VARCHAR,
        amount DECIMAL(12, 2),
        currency VARCHAR
    )
""")
con.execute("INSERT INTO sales.orders VALUES ('O000001', 'C0008', DATE '2026-01-02', 'paid', 'web', 120.50, 'EUR')")
con.execute("INSERT INTO sales.orders VALUES ('O000002', 'C0015', DATE '2026-01-03', 'pending', 'retail', 89.00, 'EUR')")
con.execute("COMMENT ON TABLE sales.orders IS 'Orders table in the warehouse.'")
con.execute("COMMENT ON COLUMN sales.orders.order_id IS 'Unique order identifier.'")
con.execute("COMMENT ON COLUMN sales.orders.amount IS 'Order amount in database.'")
con.close()
`;
  execFileSync(
    path.resolve("..", ".venv", "bin", "python"),
    ["-c", script, dbPath],
    {
      stdio: "pipe",
    },
  );
  return dbPath;
}

async function createOrdersProject(
  request: APIRequestContext,
  name: string,
  connectionId: string,
  withDownstream: boolean,
) {
  const created = await (
    await request.post("/api/projects", {
      data: { name },
    })
  ).json();
  const projectId = created.project as string;
  const worktreeId = created.id as string;
  expect(
    (
      await request.put(`/api/projects/${projectId}/connections`, {
        data: { connections: [connectionId] },
      })
    ).ok(),
  ).toBeTruthy();

  const snapshot = await (
    await request.get(`/api/worktrees/${worktreeId}`)
  ).json();
  const bundle = structuredClone(snapshot.bundle);
  bundle.flow.nodes = [
    {
      id: "orders",
      template: "load_table",
      label: "Orders",
      position: { x: 120, y: 120 },
      params: {
        connection: connectionId,
        schema: "sales",
        table: "orders",
      },
    },
  ];
  bundle.flow.edges = [];
  if (withDownstream) {
    bundle.templates.order_margin =
      "-- @label Order margin\n-- @input orders\n-- @output result\nSELECT order_id, amount AS gross_eur FROM {{ orders }};";
    bundle.flow.nodes.push({
      id: "order_margin",
      template: "order_margin",
      position: { x: 420, y: 120 },
      params: {},
    });
    bundle.flow.edges.push({
      id: "e1",
      source: "orders",
      source_handle: "result",
      target: "order_margin",
      target_handle: "orders",
    });
  }
  const saved = await request.put(`/api/worktrees/${worktreeId}`, {
    data: {
      bundle,
      revision: snapshot.revision,
    },
  });
  expect(saved.ok()).toBeTruthy();
  return { projectId, worktreeId };
}

test("shared descriptions follow a table across projects, resolve three tiers, and warn on connection delete", async ({
  page,
}) => {
  await signIn(page);
  const shotDir = process.env.DUCKPAD_VISUAL_SHOT_DIR;
  const tempDir = mkdtempSync(path.join(tmpdir(), "duckpad-shared-e2e-"));
  const dbPath = createWarehouseDb(tempDir);
  const connectorId = "shared_duckdb_e2e";
  const connectionId = "sales_warehouse_e2e";

  try {
    expect(
      (
        await page.request.put("/api/catalog/connector", {
          data: {
            id: connectorId,
            name: "Attached DuckDB E2E",
            family: "database",
            capabilities: ["read"],
            parameters: [{ name: "database", type: "file" }],
            init_sql: "ATTACH {{ database }} AS {{ alias }} (READ_ONLY);",
          },
        })
      ).ok(),
    ).toBeTruthy();
    expect(
      (
        await page.request.put("/api/catalog/connection?create=true", {
          data: {
            id: connectionId,
            name: "Sales warehouse",
            connector: connectorId,
            environments: { dev: { database: dbPath } },
          },
        })
      ).ok(),
    ).toBeTruthy();

    const projectA = await createOrdersProject(
      page.request,
      "Customer margin",
      connectionId,
      true,
    );
    const projectB = await createOrdersProject(
      page.request,
      "Returns analysis",
      connectionId,
      false,
    );

    // Run project A once to populate cached database comments.
    const run = await (
      await page.request.post(`/api/worktrees/${projectA.worktreeId}/runs`, {
        data: { environment: "dev" },
      })
    ).json();
    let finalRun: Record<string, unknown> = {};
    await expect
      .poll(
        async () => {
          finalRun = await (
            await page.request.get(`/api/runs/${run.id}`)
          ).json();
          return finalRun.status;
        },
        { timeout: 30000 },
      )
      .not.toMatch(/^(queued|preparing|running)$/);
    expect(finalRun.status, JSON.stringify(finalRun)).toBe("success");

    // Pre-seed shared descriptions via API for several columns + a project override for visual parity.
    expect(
      (
        await page.request.put(
          `/api/worktrees/${projectA.worktreeId}/shared-descriptions`,
          {
            data: {
              connection: connectionId,
              kind: "table",
              schema: "sales",
              name: "orders",
              entries: [
                {
                  target: "resource",
                  column: "",
                  description:
                    "Order ledger of the web shop and the stores. One row per order.",
                },
                {
                  target: "column",
                  column: "customer_id",
                  description:
                    "Identifier of the customer who placed the order. Matches customers.customer_id.",
                },
                {
                  target: "column",
                  column: "order_date",
                  description: "Date the order was placed.",
                },
                {
                  target: "column",
                  column: "status",
                  description:
                    "Payment status: paid, pending or refunded. Only paid orders count toward revenue.",
                },
                {
                  target: "column",
                  column: "amount",
                  description: "Net order amount in EUR.",
                },
              ],
            },
          },
        )
      ).ok(),
    ).toBeTruthy();

    // Open project A, select Orders, open Results -> Columns.
    await page.goto(
      `/worktrees/${projectA.worktreeId}/flow?environment=dev&node=orders`,
    );
    await page.getByRole("button", { name: /Results/ }).click();
    await page.getByRole("tab", { name: /Columns/ }).click();

    const results = page.getByRole("region", { name: "Results" });
    const banner = results.locator(".shared-table-banner");
    await expect(banner).toContainText("Descriptions follow the table");
    await expect(banner).toContainText("Sales warehouse");
    await expect(banner).toContainText("sales.orders");
    await expect(banner).toContainText("read by 2 projects");
    await expect(
      banner.getByRole("link", { name: /Open in catalog/i }),
    ).toBeVisible();

    // Verify tier 3 (DB comment) and tier 2 (shared description) in both Results and Inspector preview.
    await expect(results.getByText("Unique order identifier.")).toBeVisible();
    await expect(results.getByText("Comment in the database")).toBeVisible();
    await expect(
      results.getByText(
        "Order ledger of the web shop and the stores. One row per order.",
      ),
    ).toBeVisible();
    await expect(
      page
        .locator("#node-inspector")
        .getByText(
          "Order ledger of the web shop and the stores. One row per order.",
        ),
    ).toBeVisible();

    // Write a project-only override on `amount` to verify tier 1 + "Use the shared one".
    await results
      .getByRole("button", { name: "Edit: Column documentation: amount" })
      .click();
    await results.getByRole("radio", { name: /This project only/ }).check();
    await results
      .getByRole("textbox", { name: "Column documentation: amount" })
      .fill(
        "Gross order amount in EUR, VAT excluded. Margin is computed on this amount, before refunds.",
      );
    await results.getByRole("button", { name: "Save changes" }).click();
    await expect(
      results.getByText(
        "Gross order amount in EUR, VAT excluded. Margin is computed on this amount, before refunds.",
      ),
    ).toBeVisible();
    await expect(
      results.getByRole("button", { name: "Use the shared one" }),
    ).toBeVisible();

    if (shotDir) {
      await page.screenshot({
        path: path.join(shotDir, "1-columns-view.png"),
      });
    }

    // Open scope picker on `status` and check the default shared option naming Returns analysis.
    await results
      .getByRole("button", { name: "Edit: Column documentation: status" })
      .click();
    await expect(
      results.getByRole("radio", {
        name: /Every project that reads this table/,
      }),
    ).toBeChecked();
    await expect(
      results.getByText(
        "Kept with the Sales warehouse connection. Returns analysis shows it too.",
      ),
    ).toBeVisible();

    if (shotDir) {
      await results.screenshot({
        path: path.join(shotDir, "2-scope-picker.png"),
      });
    }

    // Save a shared edit on `status` and check it propagates to project B without run or commit.
    await results
      .getByRole("textbox", { name: "Column documentation: status" })
      .fill("Payment status updated for every project.");
    await results.getByRole("button", { name: "Save changes" }).click();
    await expect(
      results.getByText("Payment status updated for every project."),
    ).toBeVisible();

    // Open the Share project descriptions modal to verify non-silent conflict handling.
    await results
      .getByRole("button", { name: "Share project descriptions (1)" })
      .click();
    const shareDialog = page.getByRole("dialog", {
      name: "Share project descriptions",
    });
    await expect(shareDialog).toContainText("Net order amount in EUR.");
    await expect(
      shareDialog.getByRole("radio", { name: /Keep both/ }),
    ).toBeChecked();
    if (shotDir) {
      await page.screenshot({
        path: path.join(shotDir, "3-share-modal.png"),
      });
    }
    await shareDialog.getByRole("button", { name: "Cancel" }).click();

    // Open project B WITHOUT running or committing it: shared descriptions appear immediately!
    await page.goto(
      `/worktrees/${projectB.worktreeId}/documentation?environment=dev`,
    );
    await expect(
      page.getByText(
        "Order ledger of the web shop and the stores. One row per order.",
      ),
    ).toBeVisible();
    await expect(
      page.getByText("Payment status updated for every project."),
    ).toBeVisible();
    await expect(page.getByText("Unique order identifier.")).toBeVisible();
    if (shotDir) {
      await page.screenshot({
        path: path.join(shotDir, "4-documentation.png"),
      });
    }

    // Open Instance Settings -> Connections: verify admin-only setting & delete warning.
    await openInstanceSettings(page, "Connections");
    await page
      .locator(".connection-card")
      .filter({ hasText: "Sales warehouse" })
      .click();
    const connDialog = page.getByRole("dialog", { name: "Sales warehouse" });
    await connDialog
      .getByRole("combobox", { name: "Who can edit shared descriptions" })
      .selectOption("admins");
    await connDialog.getByRole("button", { name: "Save changes" }).click();
    await expect(connDialog).toHaveCount(0);

    await page
      .locator(".connection-card")
      .filter({ hasText: "Sales warehouse" })
      .click();
    await page
      .getByRole("dialog", { name: "Sales warehouse" })
      .getByRole("button", { name: "Delete" })
      .click();
    const deleteDialog = page.getByRole("dialog", {
      name: "Delete connection",
    });
    await expect(deleteDialog).toContainText(
      "shared descriptions kept with it and their history",
    );
    if (shotDir) {
      await page.screenshot({
        path: path.join(shotDir, "5-connection-delete.png"),
      });
    }
    await deleteDialog.getByRole("button", { name: "Delete" }).click();
    await expect(deleteDialog).toHaveCount(0);
  } finally {
    await page.request.delete(`/api/catalog/connection/${connectionId}`);
    await page.request.delete(`/api/catalog/connector/${connectorId}`);
    rmSync(tempDir, { recursive: true, force: true });
  }
});
