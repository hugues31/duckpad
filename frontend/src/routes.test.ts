// @vitest-environment happy-dom
import { matchRoutes } from "react-router";
import { expect, it } from "vitest";
import { readLineageTarget, writeLineageTarget } from "./lineageGraph";
import { codeFileUrl, projectPageUrl, worktreeUrl } from "./navigation";
import { pageRoutes } from "./routes";

/** docs/ARCHITECTURE.md "Browser navigation": every 1.x release keeps these addresses working. */
const ADDRESSES = [
  "/projects",
  "/projects/p/jobs",
  "/projects/p/settings",
  ...["participants", "connections", "python", "partitions", "extensions"]
    .concat("general")
    .map((section) => `/projects/p/settings/${section}`),
  ...["flow", "code", "documentation", "variables", "history"].map(
    (tab) => `/worktrees/w/${tab}`,
  ),
  "/instance-settings",
  ...[
    "users",
    "sso",
    "assistant",
    "git-hosts",
    "environments",
    "notifications",
    "connections",
    "extensions",
    "sql-resources",
    "monitoring",
  ].map((section) => `/instance-settings/${section}`),
  "/user-settings",
  ...["password", "ssh-key", "api-tokens", "authorized-apps"].map(
    (section) => `/user-settings/${section}`,
  ),
  "/run-approvals/a",
  "/oauth/authorize",
];

it("keeps every documented page address", () => {
  for (const address of ADDRESSES) {
    const route = matchRoutes(pageRoutes, address)?.at(-1)?.route;
    expect(route?.path, address).not.toBe("*");
  }
  expect(
    matchRoutes(pageRoutes, "/worktrees/w/unknown")?.at(-1)?.route.path,
  ).toBe("*");
});

it("writes and reads the documented query parameters", () => {
  expect(worktreeUrl("w", "flow", "prod", { node: "group::inner" })).toBe(
    "/worktrees/w/flow?environment=prod&node=group%3A%3Ainner",
  );
  expect(codeFileUrl("w", "nodes/a.sql")).toBe(
    "/worktrees/w/code?file=nodes%2Fa.sql",
  );
  expect(projectPageUrl("p", "jobs", "w", "dev")).toBe(
    "/projects/p/jobs?worktree=w&environment=dev",
  );
  const cell = {
    node: "orders",
    port: "result",
    direction: "origin" as const,
    cell: {
      dataset: "d1",
      column: "total",
      row: 3,
      node: "orders",
      port: "result",
      partition_context: undefined,
    },
  };
  const written = writeLineageTarget(new URLSearchParams(), cell);
  expect(Object.fromEntries(written)).toEqual({
    lineage: "orders",
    node: "orders",
    output: "result",
    column: "total",
    dataset: "d1",
    row: "3",
  });
  expect(readLineageTarget(written)?.cell).toEqual(cell.cell);
  const impact = new URLSearchParams(
    "lineage=orders&output=result&column=total&direction=impact",
  );
  expect(readLineageTarget(impact)).toMatchObject({
    node: "orders",
    port: "result",
    column: "total",
    direction: "impact",
  });
});
