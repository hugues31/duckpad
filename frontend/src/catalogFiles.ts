/**
 * Catalog descriptions in CSV and XLSX files: one row per column, for either a
 * single table/file or an entire connection. Absent rows never erase anything.
 */
import { decodeText, formatCsv, parseCsv, unescapeFormula } from "./csv";
import type {
  CatalogExportResponse,
  CatalogExportRow,
  CatalogResourceKind,
} from "./dataCatalogTypes";
import type { Translate } from "./i18n";
import type { ConnectorFamily } from "./types";
import { fill } from "./variables";
import {
  readXlsx,
  writeXlsx,
  type CellStyle,
  type SheetCell,
  type WriteCell,
  type WriteSheet,
} from "./xlsx";

const MAX_DESCRIPTION_LENGTH = 16000;
const BORDER = "#e2e8f0";
const HEADER: CellStyle = {
  bold: true,
  color: "#ffffff",
  fill: "#1f2937",
  vertical: "center",
};
const CELL: CellStyle = {
  vertical: "center",
  horizontal: "left",
  border: BORDER,
};
const CODE = "Consolas";

const DB_HEADERS = [
  "schema",
  "table",
  "column",
  "type",
  "description",
  "origin",
] as const;
const FILE_HEADERS = [
  "file",
  "column",
  "type",
  "description",
  "origin",
] as const;

/** Format exported catalog rows as UTF-8 CSV with a BOM for spreadsheets. */
export function catalogCsv(data: CatalogExportResponse): string {
  const isDb = data.connection.family === "database";
  const headers = isDb ? [...DB_HEADERS] : [...FILE_HEADERS];
  const rows = data.rows.map((row) =>
    isDb
      ? [
          row.schema,
          row.resource,
          row.column,
          row.type,
          row.description,
          row.origin,
        ]
      : [row.resource, row.column, row.type, row.description, row.origin],
  );
  return "\ufeff" + formatCsv([headers, ...rows]);
}

/** Build a formatted XLSX workbook with a Columns sheet and a Guide sheet. */
export function catalogWorkbook({
  data,
  date,
  t,
}: {
  data: CatalogExportResponse;
  date: Date;
  t: Translate;
}): Promise<Uint8Array> {
  const isDb = data.connection.family === "database";
  const headers = isDb ? [...DB_HEADERS] : [...FILE_HEADERS];
  const headerCells: WriteCell[] = headers.map((value) => ({
    value,
    style: HEADER,
  }));
  const bodyRows: WriteCell[][] = data.rows.map((row) => {
    const cells: WriteCell[] = [];
    if (isDb) {
      cells.push(
        { value: row.schema, style: { ...CELL, color: "#475569" } },
        { value: row.resource, style: { ...CELL, font: CODE, bold: true } },
      );
    } else {
      cells.push({
        value: row.resource,
        style: { ...CELL, font: CODE, bold: true },
      });
    }
    cells.push(
      { value: row.column, style: { ...CELL, font: CODE, bold: true } },
      {
        value: row.type || undefined,
        style: { ...CELL, font: CODE, color: "#64748b" },
      },
      {
        value: row.description || undefined,
        style: { ...CELL, wrap: true, color: "#1e293b" },
      },
      { value: row.origin || undefined, style: { ...CELL, color: "#64748b" } },
    );
    return cells;
  });

  const widths = isDb ? [18, 28, 28, 18, 56, 14] : [36, 28, 18, 56, 14];
  const columnsSheet: WriteSheet = {
    name: t("columns"),
    rows: [headerCells, ...bodyRows],
    widths,
    heights: { 0: 22 },
    freeze: { rows: 1, columns: isDb ? 3 : 2 },
    filter: true,
    landscape: true,
  };

  const title = (value: string, size = 11): WriteCell[] => [
    { value, style: { bold: true, size } },
  ];
  const line = (code: string, text: string): WriteCell[] => [
    { value: code, style: { font: CODE, bold: true, vertical: "top" } },
    { value: text, style: { wrap: true, vertical: "top" } },
  ];
  const note = (text: string): (WriteCell | null)[] => [
    null,
    { value: text, style: { wrap: true, vertical: "top" } },
  ];

  const guide: (WriteCell | null)[][] = [
    title(t("catalog"), 16),
    [
      {
        value: fill(t("catalogWorkbookExported"), {
          connection: data.connection.name,
          date: date.toISOString().slice(0, 10),
        }),
        style: { color: "#64748b" },
      },
    ],
    [],
    title(t("variablesWorkbookColumns"), 12),
    ...(isDb
      ? [
          line("schema", t("catalogGuideSchema")),
          line("table", t("catalogGuideTable")),
        ]
      : [line("file", t("catalogGuideFile"))]),
    line("column", t("catalogGuideColumn")),
    line("type", t("catalogGuideType")),
    line("description", t("catalogGuideDescription")),
    line("origin", t("catalogGuideOrigin")),
    [],
    title(t("variablesWorkbookImport"), 12),
    note(t("catalogGuideAbsentKept")),
    note(t("catalogGuideRoundTrip")),
  ];

  return writeXlsx(
    [
      columnsSheet,
      {
        name: t("variablesWorkbookGuide"),
        rows: guide,
        widths: [24, 92],
        landscape: true,
      },
    ],
    date,
  );
}

// --- Import --------------------------------------------------------------

export interface CatalogImportIssue {
  sheet?: string;
  row?: number;
  message: string;
}

export interface ImportedCatalogRow {
  sheet?: string;
  row: number;
  schema: string;
  resource: string;
  column: string;
  description: string;
}

export interface ParsedCatalogFile {
  rows: ImportedCatalogRow[];
  errors: CatalogImportIssue[];
  sheets: string[];
  ignoredSheets: string[];
  ignoredColumns: string[];
}

export interface CatalogImportScopeTarget {
  kind: CatalogResourceKind;
  schema: string;
  name: string;
}

export type CatalogImportChangeStatus =
  "added" | "changed" | "cleared" | "unchanged";

export interface CatalogImportChange {
  kind: CatalogResourceKind;
  schema: string;
  resource: string;
  column: string;
  status: CatalogImportChangeStatus;
  before: string;
  after: string;
}

export interface CatalogImportPlan {
  changes: CatalogImportChange[];
  errors: CatalogImportIssue[];
  warnings: CatalogImportIssue[];
  payload: {
    connection: string;
    resources: {
      kind: CatalogResourceKind;
      schema: string;
      name: string;
      entries: { target: "column"; column: string; description: string }[];
    }[];
  };
}

function cellText(cell: SheetCell | null): string {
  if (!cell || cell.type === "error" || cell.type === "formula") return "";
  return typeof cell.value === "boolean"
    ? String(cell.value).toUpperCase()
    : String(cell.value);
}

function normalizePath(path: string): string {
  return path
    .trim()
    .replaceAll("\\", "/")
    .split("/")
    .filter((part) => part && part !== ".")
    .join("/");
}

export function catalogIssueLocation(
  issue: Omit<CatalogImportIssue, "message">,
  t: Translate,
): string {
  if (issue.row === undefined) return "";
  return issue.sheet === undefined
    ? fill(t("importRow"), { row: issue.row })
    : fill(t("importSheetRow"), { sheet: issue.sheet, row: issue.row });
}

type FieldName = "schema" | "resource" | "column" | "description" | "info";

function matchHeader(
  header: string,
  family: ConnectorFamily,
): FieldName | null {
  const lower = header.trim().toLowerCase();
  if (lower === "column" || lower === "column_name") return "column";
  if (lower === "description") return "description";
  if (
    lower === "type" ||
    lower === "data_type" ||
    lower === "origin" ||
    lower === "from"
  )
    return "info";
  if (family === "database") {
    if (lower === "schema" || lower === "schema_name") return "schema";
    if (lower === "table" || lower === "table_name" || lower === "resource")
      return "resource";
  } else {
    if (
      lower === "file" ||
      lower === "path" ||
      lower === "resource" ||
      lower === "table"
    )
      return "resource";
    if (lower === "schema") return "info";
  }
  return null;
}

export function readCatalogTables(
  tables: { name?: string; rows: (SheetCell | null)[][] }[],
  family: ConnectorFamily,
  t: Translate,
  target?: CatalogImportScopeTarget,
): ParsedCatalogFile {
  const file: ParsedCatalogFile = {
    rows: [],
    errors: [],
    sheets: [],
    ignoredSheets: [],
    ignoredColumns: [],
  };
  const seen = new Map<string, Omit<CatalogImportIssue, "message">>();
  let tablesFound = false;

  for (const table of tables) {
    const start = table.rows.findIndex((row) => row.some(Boolean));
    if (start < 0) {
      if (table.name !== undefined) file.ignoredSheets.push(table.name);
      continue;
    }
    const headers = (table.rows[start] || []).map((cell) =>
      cellText(cell).trim(),
    );
    const hasColumnHeader = headers.some(
      (header) => matchHeader(header, family) === "column",
    );
    if (!hasColumnHeader) {
      if (table.name !== undefined) file.ignoredSheets.push(table.name);
      continue;
    }
    tablesFound = true;
    if (table.name !== undefined) file.sheets.push(table.name);

    const fieldIndex: Partial<Record<Exclude<FieldName, "info">, number>> = {};
    const activeColumns: number[] = [];
    headers.forEach((header, i) => {
      const matched = matchHeader(header, family);
      if (!matched) {
        if (header && !file.ignoredColumns.includes(header))
          file.ignoredColumns.push(header);
        return;
      }
      activeColumns.push(i);
      if (matched === "info") return;
      if (fieldIndex[matched] !== undefined) {
        file.errors.push({
          sheet: table.name,
          row: start + 1,
          message: fill(t("importDuplicateColumn"), { column: header }),
        });
      } else {
        fieldIndex[matched] = i;
      }
    });

    if (fieldIndex.description === undefined) {
      file.errors.push({
        sheet: table.name,
        row: start + 1,
        message: t("catalogImportMissingDescriptionColumn"),
      });
      continue;
    }
    if (!target) {
      if (fieldIndex.resource === undefined) {
        file.errors.push({
          sheet: table.name,
          row: start + 1,
          message: t(
            family === "database"
              ? "catalogImportMissingTableColumn"
              : "catalogImportMissingFileColumn",
          ),
        });
        continue;
      }
      if (family === "database" && fieldIndex.schema === undefined) {
        file.errors.push({
          sheet: table.name,
          row: start + 1,
          message: t("catalogImportMissingSchemaColumn"),
        });
        continue;
      }
    }

    table.rows.slice(start + 1).forEach((row, offset) => {
      if (!activeColumns.some((i) => row[i])) return;
      const where = { sheet: table.name, row: start + offset + 2 };
      const checkCell = (index: number | undefined, colLabel: string) => {
        if (index === undefined) return null;
        const cell = row[index] ?? null;
        if (cell?.type === "error") {
          file.errors.push({
            ...where,
            message: fill(t("importCellError"), {
              column: colLabel,
              value: cell.value,
            }),
          });
          return null;
        }
        if (cell?.type === "formula") {
          file.errors.push({
            ...where,
            message: fill(t("importFormula"), { column: colLabel }),
          });
          return null;
        }
        return cell;
      };

      const schemaCell = checkCell(fieldIndex.schema, "schema");
      const resourceCell = checkCell(
        fieldIndex.resource,
        family === "database" ? "table" : "file",
      );
      const columnCell = checkCell(fieldIndex.column, "column");
      const descCell = checkCell(fieldIndex.description, "description");
      if (
        (fieldIndex.schema !== undefined &&
          (row[fieldIndex.schema]?.type === "error" ||
            row[fieldIndex.schema]?.type === "formula")) ||
        (fieldIndex.resource !== undefined &&
          (row[fieldIndex.resource]?.type === "error" ||
            row[fieldIndex.resource]?.type === "formula")) ||
        (fieldIndex.column !== undefined &&
          (row[fieldIndex.column]?.type === "error" ||
            row[fieldIndex.column]?.type === "formula")) ||
        (fieldIndex.description !== undefined &&
          (row[fieldIndex.description]?.type === "error" ||
            row[fieldIndex.description]?.type === "formula"))
      ) {
        return;
      }

      const rawSchema =
        fieldIndex.schema !== undefined
          ? cellText(schemaCell).trim()
          : (target?.schema ?? "");
      const rawResource =
        fieldIndex.resource !== undefined
          ? cellText(resourceCell).trim()
          : (target?.name ?? "");
      const column = cellText(columnCell).trim();
      const description = cellText(descCell).trim();

      const schema = family === "database" ? rawSchema : "";
      const resource =
        family === "database" ? rawResource : normalizePath(rawResource);

      if (family === "database" && !schema) {
        file.errors.push({
          ...where,
          message: t("catalogImportMissingSchemaValue"),
        });
        return;
      }
      if (!resource) {
        file.errors.push({
          ...where,
          message: t(
            family === "database"
              ? "catalogImportMissingTableValue"
              : "catalogImportMissingFileValue",
          ),
        });
        return;
      }
      if (!column) {
        file.errors.push({
          ...where,
          message: t("catalogImportMissingColumnValue"),
        });
        return;
      }
      if (description.length > MAX_DESCRIPTION_LENGTH) {
        file.errors.push({
          ...where,
          message: fill(t("catalogImportDescriptionTooLong"), {
            column,
            limit: MAX_DESCRIPTION_LENGTH,
          }),
        });
        return;
      }

      if (target) {
        const wrongTarget =
          family === "database"
            ? schema !== target.schema || resource !== target.name
            : resource !== normalizePath(target.name);
        if (wrongTarget) {
          file.errors.push({
            ...where,
            message: fill(t("catalogImportWrongResource"), {
              found: schema ? `${schema}.${resource}` : resource,
              expected: target.schema
                ? `${target.schema}.${target.name}`
                : target.name,
            }),
          });
          return;
        }
      }

      const dedupKey = `${schema}\0${resource}\0${column.toLowerCase()}`;
      const previous = seen.get(dedupKey);
      if (previous) {
        file.errors.push({
          ...where,
          message: fill(t("catalogImportDuplicateRow"), {
            column: schema
              ? `${schema}.${resource}.${column}`
              : `${resource}.${column}`,
            location: catalogIssueLocation(previous, t),
          }),
        });
        return;
      }
      seen.set(dedupKey, where);
      file.rows.push({ ...where, schema, resource, column, description });
    });
  }

  if (!tablesFound) {
    file.errors.push({ message: t("catalogImportNoColumnHeader") });
  }
  return file;
}

/** Read a CSV or XLSX file selected by the user. */
export async function readCatalogFile(
  file: Blob & { name: string },
  family: ConnectorFamily,
  t: Translate,
  target?: CatalogImportScopeTarget,
): Promise<ParsedCatalogFile> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  if (/\.xlsx$/i.test(file.name)) {
    return readCatalogTables(await readXlsx(bytes), family, t, target);
  }
  const { rows } = parseCsv(decodeText(bytes));
  const cells = rows.map((row) =>
    row.map((field): SheetCell | null => {
      const value = unescapeFormula(field);
      return value.trim() === "" ? null : { type: "text", value };
    }),
  );
  return readCatalogTables([{ rows: cells }], family, t, target);
}

/** Compare parsed spreadsheet rows against the current catalog state to produce an exact change plan. */
export function planCatalogImport(
  current: CatalogExportResponse,
  file: ParsedCatalogFile,
  t: Translate,
): CatalogImportPlan {
  const kind: CatalogResourceKind =
    current.connection.family === "database" ? "table" : "file";
  const currentByKey = new Map<string, CatalogExportRow>();
  const knownResources = new Set<string>();
  for (const row of current.rows) {
    const resKey = `${row.schema}\0${row.resource}`;
    knownResources.add(resKey);
    currentByKey.set(`${resKey}\0${row.column.toLowerCase()}`, row);
  }

  const changes: CatalogImportChange[] = [];
  const warnings: CatalogImportIssue[] = [];
  const grouped = new Map<
    string,
    {
      kind: CatalogResourceKind;
      schema: string;
      name: string;
      entries: { target: "column"; column: string; description: string }[];
    }
  >();

  for (const row of file.rows) {
    const resKey = `${row.schema}\0${row.resource}`;
    const existing = currentByKey.get(`${resKey}\0${row.column.toLowerCase()}`);
    const canonicalColumn = existing?.column ?? row.column;
    const currentEffective = (existing?.description ?? "").trim();
    const currentShared = (existing?.shared_description ?? "").trim();
    const currentDb = (existing?.database_comment ?? "").trim();
    const nextText = row.description.trim();

    if (!existing && knownResources.size > 0) {
      warnings.push({
        sheet: row.sheet,
        row: row.row,
        message: fill(
          knownResources.has(resKey)
            ? t("catalogImportUnknownColumn")
            : t("catalogImportUnknownResource"),
          {
            resource: row.schema
              ? `${row.schema}.${row.resource}`
              : row.resource,
            column: row.column,
          },
        ),
      });
    }

    if (nextText === currentEffective) {
      changes.push({
        kind,
        schema: row.schema,
        resource: row.resource,
        column: canonicalColumn,
        status: "unchanged",
        before: currentEffective,
        after: nextText,
      });
      continue;
    }

    if (nextText === "" && !currentShared && currentDb) {
      // Cannot erase a comment that lives in the source database.
      warnings.push({
        sheet: row.sheet,
        row: row.row,
        message: fill(t("catalogImportCannotClearDbComment"), {
          column: canonicalColumn,
        }),
      });
      changes.push({
        kind,
        schema: row.schema,
        resource: row.resource,
        column: canonicalColumn,
        status: "unchanged",
        before: currentEffective,
        after: currentEffective,
      });
      continue;
    }

    const status: CatalogImportChangeStatus =
      nextText === ""
        ? "cleared"
        : currentEffective === ""
          ? "added"
          : "changed";
    const afterDisplay = nextText === "" ? currentDb : nextText;
    changes.push({
      kind,
      schema: row.schema,
      resource: row.resource,
      column: canonicalColumn,
      status,
      before: currentEffective,
      after: afterDisplay,
    });

    const group = grouped.get(resKey) ?? {
      kind,
      schema: row.schema,
      name: row.resource,
      entries: [],
    };
    group.entries.push({
      target: "column",
      column: canonicalColumn,
      description: nextText,
    });
    grouped.set(resKey, group);
  }

  return {
    changes,
    errors: [...file.errors],
    warnings,
    payload: {
      connection: current.connection.id,
      resources: [...grouped.values()],
    },
  };
}
