import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { deferred, openInstanceSettings, signIn } from "./helpers";

test.setTimeout(120000);

function createCatalogWarehouse(dir: string) {
  const dbPath = path.join(dir, "sales_warehouse.duckdb");
  const script = `
import duckdb, sys
con = duckdb.connect(sys.argv[1])
con.execute("""
    CREATE TABLE main.channel_fees (channel VARCHAR, fee_rate DECIMAL(6, 4));
    CREATE TABLE main.customers (customer_id VARCHAR, customer_name VARCHAR, region VARCHAR, segment VARCHAR);
    CREATE TABLE main.order_lines (line_id VARCHAR, order_id VARCHAR, product_id VARCHAR, qty INTEGER, unit_price DECIMAL(12, 2));
    CREATE TABLE main.orders (
        order_id VARCHAR,
        customer_id VARCHAR,
        order_date DATE,
        status VARCHAR,
        channel VARCHAR,
        amount DECIMAL(12, 2),
        currency VARCHAR
    );
    CREATE VIEW main.paid_orders AS SELECT order_id, customer_id, order_date, status, channel, amount, currency FROM main.orders WHERE status = 'paid';
    CREATE TABLE main.products (product_id VARCHAR, name VARCHAR, category VARCHAR, sku VARCHAR);
    CREATE TABLE main.stores (store_id VARCHAR, store_name VARCHAR, country VARCHAR);
""")
con.execute("INSERT INTO main.orders VALUES ('O1', 'C1', DATE '2026-10-01', 'paid', 'Web', 120.50, 'EUR')")
con.execute("COMMENT ON TABLE main.orders IS 'Order ledger of the web shop and the stores. One row per order.'")
con.execute("COMMENT ON COLUMN main.orders.order_id IS 'Unique order identifier.'")
con.execute("COMMENT ON COLUMN main.orders.amount IS 'Gross order amount, VAT excluded.'")
con.close()
`;
  execFileSync(
    path.resolve("..", ".venv", "bin", "python"),
    ["-c", script, dbPath],
    { stdio: "pipe" },
  );
  return dbPath;
}

function createCatalogStorage(dir: string) {
  const root = path.join(dir, "sample-storage");
  mkdirSync(path.join(root, "reports", "2026"), { recursive: true });
  writeFileSync(
    path.join(root, "orders.csv"),
    "order_id,customer_id,order_date,status,channel,amount\n1,10,2026-10-01,paid,Web,99.5\n",
  );
  writeFileSync(
    path.join(root, "reports", "2026", "quarterly.csv"),
    "quarter,net_revenue\nQ4,15000\n",
  );
  return root;
}

async function createOrdersProject(
  request: APIRequestContext,
  name: string,
  connectionId: string,
  nodeLabel: string,
  amountOverride?: string,
) {
  const created = await (
    await request.post("/api/projects", { data: { name } })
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
      label: nodeLabel,
      position: { x: 120, y: 120 },
      params: {
        connection: connectionId,
        schema: "main",
        table: "orders",
      },
    },
  ];
  bundle.flow.edges = [];
  if (amountOverride) {
    bundle.documentation = {
      ...bundle.documentation,
      columns: {
        "orders:result": { amount: amountOverride },
      },
    };
  }
  const saved = await request.put(`/api/worktrees/${worktreeId}`, {
    data: { bundle, revision: snapshot.revision },
  });
  expect(saved.ok()).toBeTruthy();
  return { projectId, worktreeId };
}

test("catalog page covers refresh, search, inline edit, history restore, overrides, folder browser, import/export, 320px and accessibility", async ({
  page,
}) => {
  await signIn(page);
  const shotDir = process.env.DUCKPAD_VISUAL_SHOT_DIR;
  const tempDir = mkdtempSync(path.join(tmpdir(), "duckpad-catalog-e2e-"));
  const dbPath = createCatalogWarehouse(tempDir);
  const storageRoot = createCatalogStorage(tempDir);
  const connectorId = "catalog_duckdb_e2e";
  const dbConnId = "catalog_wh_e2e";
  const storageConnId = "catalog_files_e2e";
  const createdProjects: string[] = [];

  try {
    // 1. Verify Environments panel shows "Feeds the catalog" on prod and replacement warning on dev.
    await openInstanceSettings(page, "Environments");
    await expect(page.getByText("Feeds the catalog")).toBeVisible();
    await page.getByRole("button", { name: /^Edit · dev/i }).click();
    await page.getByLabel("Feeds the catalog").check();
    await expect(
      page.getByText(/Saving removes this setting from prod/i),
    ).toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).click();

    // 2. Register database and storage connections for prod (catalog environment).
    expect(
      (
        await page.request.put("/api/catalog/connector?create=true", {
          data: {
            id: connectorId,
            name: "DuckDB file",
            family: "database",
            capabilities: ["read"],
            parameters: [{ name: "database", type: "file" }],
            init_sql: "ATTACH {{ database }} AS {{ alias }};",
          },
        })
      ).ok(),
    ).toBeTruthy();
    expect(
      (
        await page.request.put("/api/catalog/connection?create=true", {
          data: {
            id: dbConnId,
            name: "Sales warehouse",
            connector: connectorId,
            environments: {
              dev: { database: dbPath },
              prod: { database: dbPath },
            },
          },
        })
      ).ok(),
    ).toBeTruthy();
    expect(
      (
        await page.request.put("/api/catalog/connection?create=true", {
          data: {
            id: storageConnId,
            name: "Catalog test files",
            connector: "folder",
            environments: {
              dev: { root: storageRoot },
              prod: { root: storageRoot },
            },
          },
        })
      ).ok(),
    ).toBeTruthy();

    // Create two projects reading main.orders; one overrides `amount`.
    const customerMargin = await createOrdersProject(
      page.request,
      "Customer margin",
      dbConnId,
      "Orders",
      "Net amount after rebates (project override).",
    );
    createdProjects.push(customerMargin.projectId);
    const returnsAnalysis = await createOrdersProject(
      page.request,
      "Returns analysis",
      dbConnId,
      "Orders",
    );
    createdProjects.push(returnsAnalysis.projectId);

    // Pre-populate shared descriptions on orders so coverage matches the mockup (6/7).
    expect(
      (
        await page.request.put("/api/data-catalog/descriptions", {
          data: {
            connection: dbConnId,
            kind: "table",
            schema: "main",
            name: "orders",
            entries: [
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
                column: "channel",
                description:
                  "Sales channel used for the order (Web, Retail or Partner). Determines the fee rate.",
              },
            ],
          },
        })
      ).ok(),
    ).toBeTruthy();

    // Refresh database schema on demand.
    expect(
      (
        await page.request.post(
          `/api/data-catalog/connections/${dbConnId}/refresh`,
        )
      ).ok(),
    ).toBeTruthy();

    // 3. Open Results -> Columns in Customer margin and follow "Open in catalog".
    await page.goto(
      `/worktrees/${customerMargin.worktreeId}/flow?environment=prod`,
    );
    await page.getByText("Orders", { exact: true }).first().click();
    await page.getByRole("tab", { name: /^Columns/ }).click();
    const openInCatalog = page.getByRole("link", { name: "Open in catalog" });
    await expect(openInCatalog).toBeVisible();
    await openInCatalog.click();

    await expect(page).toHaveURL(/\/catalog\?/);
    await expect(page.getByRole("heading", { name: "Catalog" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "orders" })).toBeVisible();
    await expect(page.getByText("6/7").first()).toBeVisible();
    await expect(page.getByText("DECIMAL(12,2)")).toBeVisible();
    await expect(
      page.getByText("Comment in the database").first(),
    ).toBeVisible();
    await expect(
      page.getByRole("link", { name: /Customer margin.*Orders/ }),
    ).toBeVisible();
    await expect(
      page.getByRole("link", { name: /Returns analysis.*Orders/ }),
    ).toBeVisible();
    await expect(
      page.getByText(/Customer margin replaces the description of/),
    ).toBeVisible();

    if (shotDir) {
      await page.setViewportSize({ width: 1440, height: 820 });
      await page.screenshot({
        path: path.join(shotDir, "catalog-desktop.png"),
      });
    }

    // 4. Compare project overrides modal.
    await page.getByRole("button", { name: "Compare" }).click();
    await expect(
      page.getByText("Net amount after rebates (project override)."),
    ).toBeVisible();
    await page.keyboard.press("Escape");

    // 5. Inline edit `currency`, then verify History and Restore.
    await page
      .getByRole("button", { name: "Edit description · currency" })
      .click();
    const textarea = page.getByLabel("Edit description of currency");
    await textarea.fill("ISO 4217 currency code (e.g. EUR).");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(textarea).toBeHidden();
    await expect(
      page.getByText("ISO 4217 currency code (e.g. EUR)."),
    ).toBeVisible();

    await page
      .getByRole("button", { name: "Edit description · currency" })
      .click();
    const secondTextarea = page.getByLabel("Edit description of currency");
    await secondTextarea.fill("Updated currency note.");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(secondTextarea).toBeHidden();
    await expect(page.getByText("Updated currency note.")).toBeVisible();

    await page.getByRole("button", { name: "History" }).click();
    await expect(
      page.getByText("ISO 4217 currency code (e.g. EUR).").first(),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "Restore previous" })
      .first()
      .click();
    await expect(page.getByText("Description restored.")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(
      page.getByText("ISO 4217 currency code (e.g. EUR)."),
    ).toBeVisible();

    // 6. Folder-by-folder storage browsing + file schema inspection.
    await page
      .getByRole("button", { name: "Browse folders… · Catalog test files" })
      .click();
    await page.getByRole("button", { name: "reports/" }).click();
    await page.getByRole("button", { name: "2026/" }).click();
    await page.getByRole("button", { name: "quarterly.csv" }).click();
    await expect(
      page.getByRole("heading", { name: "reports/2026/quarterly.csv" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Inspect schema" }).first().click();
    await expect(page.getByText("net_revenue")).toBeVisible();

    // 7. Search (accent- and case-insensitive) & CSV export -> edit -> import round-trip.
    const searchInput = page.getByPlaceholder(
      "Search tables, columns, measures and descriptions…",
    );
    await searchInput.fill("VAT EXCLUDED");
    // The title of a result adds what matched. Other specs list an orders.csv file.
    const ordersResult = page.getByTitle(/^orders — /);
    await expect(ordersResult).toBeVisible();
    await ordersResult.click();
    await searchInput.fill("");
    // The page loads again without the search: the title no longer tells a match.
    await expect(page.getByTitle("orders", { exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "orders" })).toBeVisible();

    // A search keeps the description being written, even of a table it leaves out.
    await page
      .getByRole("button", { name: "Edit description · currency" })
      .click();
    const unsaved = page.getByLabel("Edit description of currency");
    await unsaved.fill("Unsaved currency note.");
    await searchInput.fill("fee_rate");
    await expect(page.getByTitle(/^channel_fees — /)).toBeVisible();
    await expect(page.getByTitle("orders", { exact: true })).toBeHidden();
    await expect(unsaved).toHaveValue("Unsaved currency note.");
    await page.getByRole("button", { name: "Cancel" }).click();
    await searchInput.fill("");
    await expect(page.getByTitle("orders", { exact: true })).toBeVisible();

    // 7b. Switching columns, tables, or files preserves drafts; Save/Cancel clears them;
    // concurrent edits warn instead of overwriting silently.
    await page
      .getByRole("button", { name: "Edit description · currency" })
      .click();
    await page
      .getByLabel("Edit description of currency")
      .fill("Draft currency across columns");
    await page
      .getByRole("button", { name: "Edit description · status" })
      .click();
    await expect(page.getByText("Draft currency across columns")).toBeVisible();
    await expect(page.getByText("Unsaved", { exact: true })).toBeVisible();
    await page
      .getByRole("button", { name: "Edit description · currency" })
      .click();
    await expect(page.getByLabel("Edit description of currency")).toHaveValue(
      "Draft currency across columns",
    );
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByText("Draft currency across columns")).toBeHidden();

    // Switching tables preserves a table description draft and shows an indicator in the sidebar.
    await page
      .getByRole("button", { name: "Edit description · orders" })
      .click();
    const resourceEditor = page.getByRole("textbox", {
      name: "Edit description",
      exact: true,
    });
    await resourceEditor.fill("Orders table draft across switches");
    await page.getByTitle("customers", { exact: true }).click();
    await expect(
      page.getByRole("heading", { name: "customers" }),
    ).toBeVisible();
    await expect(page.getByTitle("1 draft")).toBeVisible();
    await page.getByTitle("orders", { exact: true }).click();
    await expect(resourceEditor).toHaveValue(
      "Orders table draft across switches",
    );
    // Leaving the Catalog page warns before discarding unsaved drafts.
    await page.getByRole("link", { name: "Duckpad — Projects" }).click();
    const leaveDialog = page.getByRole("dialog", { name: "Unsaved changes" });
    await expect(leaveDialog).toBeVisible();
    await leaveDialog
      .getByRole("button", { name: "Stay on this page" })
      .click();
    await expect(leaveDialog).toBeHidden();
    await expect(resourceEditor).toHaveValue(
      "Orders table draft across switches",
    );
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByTitle("1 draft")).toBeHidden();

    // Switching away from a file preserves its file and column drafts.
    await page
      .getByTitle("reports/2026/quarterly.csv", { exact: true })
      .click();
    await expect(
      page.getByRole("heading", { name: "reports/2026/quarterly.csv" }),
    ).toBeVisible();
    await page
      .getByRole("button", {
        name: "Edit description · reports/2026/quarterly.csv",
      })
      .click();
    await resourceEditor.fill("Quarterly revenue CSV draft");
    await page
      .getByRole("button", { name: "Edit description · net_revenue" })
      .click();
    await page
      .getByLabel("Edit description of net_revenue")
      .fill("Net revenue column draft");
    await page.getByTitle("orders", { exact: true }).click();
    await expect(page.getByRole("heading", { name: "orders" })).toBeVisible();
    await expect(page.getByTitle("2 drafts")).toBeVisible();
    await page
      .getByTitle("reports/2026/quarterly.csv", { exact: true })
      .click();
    await expect(resourceEditor).toHaveValue("Quarterly revenue CSV draft");
    await expect(
      page.getByLabel("Edit description of net_revenue"),
    ).toHaveValue("Net revenue column draft");
    await page.getByRole("button", { name: "Cancel" }).first().click();
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByTitle("2 drafts")).toBeHidden();

    // Concurrent edit while away warns and does not overwrite without explicit confirmation.
    await page.getByTitle("orders", { exact: true }).click();
    await expect(page.getByRole("heading", { name: "orders" })).toBeVisible();
    await page
      .getByRole("button", { name: "Edit description · currency" })
      .click();
    await page
      .getByLabel("Edit description of currency")
      .fill("Local competing currency draft");
    expect(
      (
        await page.request.put("/api/data-catalog/descriptions", {
          data: {
            connection: dbConnId,
            kind: "table",
            schema: "main",
            name: "orders",
            entries: [
              {
                target: "column",
                column: "currency",
                description: "Concurrent remote currency note.",
              },
            ],
          },
        })
      ).ok(),
    ).toBeTruthy();
    await page.getByRole("button", { name: "Save" }).click();
    await expect(
      page.getByText(/updated this description while you were writing/),
    ).toBeVisible();
    await expect(
      page.getByText("Concurrent remote currency note."),
    ).toBeVisible();
    await expect(page.getByLabel("Edit description of currency")).toHaveValue(
      "Local competing currency draft",
    );
    // Accessibility check while the draft badge and conflict banner are visible.
    const conflictA11y = await new AxeBuilder({ page })
      .include(".catalog-page")
      .analyze();
    expect(conflictA11y.violations).toEqual([]);
    await page.getByRole("button", { name: "Keep current" }).click();
    await expect(
      page.getByText("Concurrent remote currency note."),
    ).toBeVisible();

    // Import edited CSV for main.orders (leaving absent columns unchanged).
    const importCsv = [
      "schema,table,column,description",
      "main,orders,order_id,Unique order identifier.",
      "main,orders,currency,Three-letter ISO currency code.",
    ].join("\n");
    const fileChooserPromise = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: "Import…" }).click();
    await page.getByRole("menuitem", { name: /Import for this table/ }).click();
    const chooser = await fileChooserPromise;
    await chooser.setFiles({
      name: "orders-descriptions.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(importCsv, "utf-8"),
    });
    await expect(page.getByText("1 changed")).toBeVisible();
    await expect(page.getByText("1 unchanged")).toBeVisible();
    // The import reads the table again: hold that answer until another one is open.
    const late = deferred();
    await page.route(
      /\/data-catalog\/resource\?.*name=orders$/,
      async (route) => {
        const response = await route.fetch();
        await late.promise;
        await route.fulfill({ response });
      },
      { times: 1 },
    );
    await page.getByRole("button", { name: "Import descriptions" }).click();
    await expect(
      page.getByText("Three-letter ISO currency code."),
    ).toBeVisible();

    // 8. Keyboard navigation in sidebar + Accessibility check + 320px responsive check.
    const listRegion = page.getByRole("region", {
      name: "Catalog tables and files",
    });
    await listRegion.focus();
    await page.keyboard.press("ArrowDown");
    const nextTable = page.getByRole("heading", { name: "paid_orders" });
    await expect(nextTable).toBeVisible();
    const answered = page.waitForResponse(/name=orders$/);
    late.resolve();
    await answered;
    await page.waitForTimeout(300);
    await expect(nextTable).toBeVisible();

    const accessibility = await new AxeBuilder({ page })
      .include(".catalog-page")
      .analyze();
    expect(accessibility.violations).toEqual([]);

    await page.setViewportSize({ width: 320, height: 640 });
    const overflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
    if (shotDir) {
      await page.screenshot({
        path: path.join(shotDir, "catalog-mobile-320.png"),
      });
    }
  } finally {
    for (const projectId of createdProjects) {
      await page.request.delete(`/api/projects/${projectId}`).catch(() => {});
    }
    await page.request
      .delete(`/api/catalog/connection/${dbConnId}`)
      .catch(() => {});
    await page.request
      .delete(`/api/catalog/connection/${storageConnId}`)
      .catch(() => {});
    await page.request
      .delete(`/api/catalog/connector/${connectorId}`)
      .catch(() => {});
    rmSync(tempDir, { recursive: true, force: true });
  }
});
