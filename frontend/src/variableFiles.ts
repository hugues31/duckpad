/**
 * Project variables in spreadsheet files: one row per variable, with its type,
 * description, default value and one column per environment. CSV and XLSX
 * files share the layout; workbooks are formatted and may spread variables
 * over several sheets.
 */
import { decodeText, formatCsv, parseCsv, unescapeFormula } from "./csv";
import type { Translate } from "./i18n";
import { baseType, typeOptions } from "./parameterType";
import type { Environment, Json } from "./types";
import {
  fill,
  hasUnsafeInteger,
  looksSecret,
  sameValue,
  validValue,
  variableNameError,
  type Declaration,
} from "./variables";
import {
  columnName,
  readXlsx,
  writeXlsx,
  type CellStyle,
  type CellValue,
  type Sheet,
  type SheetCell,
  type WriteCell,
  type WriteSheet,
} from "./xlsx";

export type Declarations = Record<string, Declaration>;

const FIXED_COLUMNS = ["name", "type", "description", "default"] as const;
const SOURCE_COLUMNS = ["source_node", "source_port", "source_column"] as const;
const RESERVED = new Set<string>([...FIXED_COLUMNS, ...SOURCE_COLUMNS]);
/** The types offered in the type column of a workbook; choices list their options. */
const LISTED_TYPES = [
  "text",
  "number",
  "boolean",
  "date",
  "identifier",
  "list<text>",
  "list<number>",
];
/** How a cell holds an empty text, since an empty cell means no value. */
const EMPTY_TEXT = '""';
const NUMBER = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;

/** The header of an environment column: its ID, prefixed when it names another column. */
export const environmentHeader = (id: string) =>
  RESERVED.has(id.toLowerCase()) ? `env:${id}` : id;

/** Environment IDs in column order: the instance's, then others that values still use. */
export function exportEnvironments(
  variables: Declarations,
  environments: string[],
) {
  const others = new Set<string>();
  for (const declaration of Object.values(variables))
    for (const key of Object.keys(declaration.environments || {}))
      if (!environments.includes(key)) others.add(key);
  return [...environments, ...[...others].sort()];
}

/** JSON with sorted object keys, to compare declarations written in any order. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object")
    return `{${Object.keys(value)
      .sort()
      .map(
        (key) =>
          `${JSON.stringify(key)}:${canonical((value as Record<string, unknown>)[key])}`,
      )
      .join(",")}}`;
  return JSON.stringify(value) ?? "undefined";
}
const same = (a: unknown, b: unknown) => canonical(a) === canonical(b);

function parseNumber(text: string, decimalComma: boolean) {
  let value = text.trim();
  if (decimalComma && !value.includes(".")) value = value.replace(",", ".");
  return NUMBER.test(value) && Number.isFinite(Number(value))
    ? Number(value)
    : undefined;
}

/** List items written one per line, or separated by commas on a single line. */
function parseList(text: string, type: string, decimalComma = false) {
  const trimmed = text.trim();
  if (trimmed.startsWith("["))
    try {
      const items: unknown = JSON.parse(trimmed);
      if (Array.isArray(items)) return items as Json[];
    } catch {
      // Not JSON: an item that starts with a bracket.
    }
  const lines = /\r\n|\r|\n/;
  // With decimal commas, `1,5` is one number: such lists take one item per line.
  const items = (
    lines.test(text)
      ? text.split(lines)
      : type === "list<number>" && decimalComma
        ? [text]
        : text.split(",")
  )
    .map((item) => item.trim())
    .filter((item) => item !== "");
  return type === "list<number>"
    ? items.map((item) => parseNumber(item, decimalComma) ?? item)
    : items;
}

/** A list as one item per line, or as JSON when lines would not read back the same. */
function listText(type: string, items: Json[]) {
  const lines = items
    .map((item) => (typeof item === "string" ? item : JSON.stringify(item)))
    .join("\n");
  return items.length && same(parseList(lines, type), items)
    ? lines
    : JSON.stringify(items);
}

/** A declared value as a cell: typed when spreadsheets have the type, else text. */
export function valueCell(type: string, value: Json | undefined) {
  if (value === undefined) return undefined;
  if (baseType(type) === "list" && Array.isArray(value))
    return listText(type, value);
  if (baseType(type) === "date" && validValue("date", value))
    return { date: value as string };
  if (typeof value === "number" || typeof value === "boolean") return value;
  if (typeof value === "string") return value === "" ? EMPTY_TEXT : value;
  return JSON.stringify(value);
}

const cellText = (cell: CellValue | undefined) =>
  cell === undefined ? "" : typeof cell === "object" ? cell.date : String(cell);

/** What a read cell shows, for messages. */
const shownCell = (cell: SheetCell) => String(cell.value);

interface Column {
  header: string;
  /** A fixed or source column, or else an environment ID. */
  field?: string;
  environment?: string;
}

/** The columns of an export, in order. */
function exportColumns(variables: Declarations, environments: string[]) {
  const columns: Column[] = FIXED_COLUMNS.map((field) => ({
    header: field,
    field,
  }));
  for (const id of exportEnvironments(variables, environments))
    columns.push({ header: environmentHeader(id), environment: id });
  if (Object.values(variables).some((declaration) => declaration.from))
    for (const field of SOURCE_COLUMNS) columns.push({ header: field, field });
  return columns;
}

/** The cell of a declaration in a column. */
function exportCell(
  name: string,
  declaration: Declaration,
  column: Column,
): CellValue | undefined {
  if (column.environment !== undefined)
    return declaration.from
      ? undefined
      : valueCell(
          declaration.type,
          declaration.environments?.[column.environment],
        );
  switch (column.field) {
    case "name":
      return name;
    case "type":
      return declaration.type;
    case "description":
      return declaration.description || undefined;
    case "default":
      return declaration.from
        ? undefined
        : valueCell(declaration.type, declaration.default);
    case "source_node":
      return declaration.from?.node;
    case "source_port":
      return declaration.from?.port;
    default:
      return declaration.from?.column;
  }
}

/** The variables as CSV text, starting with a byte order mark for spreadsheets. */
export function variablesCsv(variables: Declarations, environments: string[]) {
  const columns = exportColumns(variables, environments);
  return (
    "\ufeff" +
    formatCsv([
      columns.map((column) => column.header),
      ...Object.entries(variables).map(([name, declaration]) =>
        columns.map((column) =>
          cellText(exportCell(name, declaration, column)),
        ),
      ),
    ])
  );
}

/** Black or white, whichever reads better on a background color. */
function contrast(color: string) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16));
  return 0.299 * r + 0.587 * g + 0.114 * b > 160 ? "#1f2937" : "#ffffff";
}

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

/** The variables as a formatted workbook, with a guide sheet. */
export function variablesWorkbook({
  variables,
  environments,
  project,
  branch,
  date,
  t,
}: {
  variables: Declarations;
  environments: Environment[];
  project: string;
  branch: string;
  date: Date;
  t: Translate;
}) {
  const ids = environments.map((item) => item.id);
  const columns = exportColumns(variables, ids);
  const entries = Object.entries(variables);
  const header: WriteCell[] = columns.map((column) => {
    const environment = environments.find(
      (item) => item.id === column.environment,
    );
    const color = environment?.color.match(/^#[0-9a-f]{6}$/i)
      ? environment.color
      : column.environment !== undefined
        ? "#64748b"
        : undefined;
    return {
      value: column.header,
      style: color
        ? { ...HEADER, fill: color, color: contrast(color) }
        : HEADER,
    };
  });
  const rows = entries.map(([name, declaration]) =>
    columns.map((column): WriteCell => {
      const value = exportCell(name, declaration, column);
      const values =
        column.environment !== undefined || column.field === "default";
      const style: CellStyle =
        column.field === "name"
          ? { ...CELL, bold: true, font: CODE }
          : column.field === "type"
            ? { ...CELL, color: "#64748b" }
            : column.field === "description"
              ? { ...CELL, wrap: true, color: "#334155" }
              : column.field?.startsWith("source_")
                ? { ...CELL, font: CODE, color: "#475569" }
                : {
                    ...CELL,
                    wrap: true,
                    // Computed variables take no values: the cells are greyed out.
                    ...(values && declaration.from ? { fill: "#f1f5f9" } : {}),
                  };
      return { value, style };
    }),
  );
  // Widths count characters of the default font; code fonts are wider.
  const width = (column: Column, base: number, max: number, scale = 1) =>
    Math.min(
      max,
      Math.max(
        base,
        column.header.length + 4,
        ...entries.map(([name, declaration]) =>
          Math.max(
            ...cellText(exportCell(name, declaration, column))
              .split("\n")
              .map((line) => Math.ceil(line.length * scale) + 3),
          ),
        ),
      ),
    );
  const widths = columns.map((column) =>
    column.field === "description"
      ? 48
      : column.field === "name"
        ? width(column, 18, 48, 1.25)
        : column.field === "type"
          ? width(column, 12, 32)
          : column.field?.startsWith("source_")
            ? width(column, 14, 32, 1.2)
            : width(column, 14, 40),
  );
  // Drop-down lists, also for rows added below the variables.
  const last = Math.max(entries.length + 1, 200);
  const typeColumn = columnName(columns.findIndex((c) => c.field === "type"));
  const validations: WriteSheet["validations"] = [
    {
      range: `${typeColumn}2:${typeColumn}${last}`,
      list: LISTED_TYPES,
      strict: false,
    },
  ];
  const valueIndexes = columns.flatMap((column, i) =>
    column.environment !== undefined || column.field === "default" ? [i] : [],
  );
  const valueRange = (row: number) =>
    valueIndexes.map((i) => `${columnName(i)}${row}`).join(" ");
  entries.forEach(([, declaration], i) => {
    const kind = baseType(declaration.type);
    if (declaration.from) return;
    const options =
      kind === "choice"
        ? typeOptions(declaration.type)
        : kind === "boolean"
          ? ["TRUE", "FALSE"]
          : [];
    if (
      options.length &&
      !options.some((option) => /[",]/.test(option)) &&
      options.join(",").length <= 250
    )
      validations.push({
        range: valueRange(i + 2),
        list: options,
        strict: kind === "choice",
      });
  });
  const variablesSheet: WriteSheet = {
    name: t("variables"),
    rows: [header, ...rows],
    widths,
    heights: { 0: 22 },
    freeze: { rows: 1, columns: 1 },
    filter: true,
    validations,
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
    title(t("projectVariables"), 16),
    [
      {
        value: fill(t("variablesWorkbookExported"), {
          project,
          branch,
          date: date.toISOString().slice(0, 10),
        }),
        style: { color: "#64748b" },
      },
    ],
    [],
    title(t("variablesWorkbookColumns"), 12),
    line("name", t("variablesGuideName")),
    line("type", t("variablesGuideType")),
    line("description", t("variablesGuideDescription")),
    line("default", t("variablesGuideDefault")),
    ...columns
      .filter((column) => column.environment !== undefined)
      .map((column) =>
        line(
          column.header,
          fill(t("variablesGuideEnvironment"), {
            environment:
              environments.find((item) => item.id === column.environment)
                ?.label || column.environment!,
          }),
        ),
      ),
    line(SOURCE_COLUMNS.join(", "), t("variablesGuideSource")),
    [],
    title(t("variablesWorkbookValues"), 12),
    note(t("variablesGuideLists")),
    note(t("variablesGuideDates")),
    note(t("variablesGuideEmptyText")),
    [],
    title(t("variablesWorkbookImport"), 12),
    note(t("variablesGuideSheets")),
    note(t("variablesGuideFormulas")),
    note(t("variablesGuideMerge")),
  ];
  return writeXlsx(
    [
      variablesSheet,
      {
        name: t("variablesWorkbookGuide"),
        rows: guide,
        widths: [28, 96],
        landscape: true,
      },
    ],
    date,
  );
}

// --- Import --------------------------------------------------------------

/** A problem found in a file, at a sheet and row when it has one. */
export interface ImportIssue {
  sheet?: string;
  row?: number;
  message: string;
}

/** A variable row of a file: only the columns the file has are defined. */
export interface ImportedVariable {
  name: string;
  sheet?: string;
  row: number;
  type?: string;
  description?: string;
  /** Null when the cell is empty: no default value. */
  default?: Json | null;
  /** Null when the cell is empty: the environment uses the default. */
  environments: Record<string, Json | null>;
  /** Null when the source cells are empty: a fixed value. */
  from?: NonNullable<Declaration["from"]> | null;
  /** The value columns with a value, refused for computed variables. */
  values: string[];
}

export interface ImportFile {
  variables: ImportedVariable[];
  errors: ImportIssue[];
  /** Variable sheets read; empty for a CSV file. */
  sheets: string[];
  ignoredSheets: string[];
  ignoredColumns: string[];
}

/** A variable type in canonical form, or null when it is not one. */
export function normalizedType(text: string) {
  const type = text.trim();
  const lower = type.toLowerCase();
  if (["text", "number", "boolean", "date", "identifier"].includes(lower))
    return lower;
  const list = /^list\s*<\s*(text|number)\s*>$/i.exec(type);
  if (list) return `list<${list[1].toLowerCase()}>`;
  const choice = /^choice\s*\(([\s\S]*)\)$/i.exec(type);
  if (!choice || /[()]/.test(choice[1])) return null;
  // `choice(a, b)` is accepted as `choice(a|b)`, the form variables.json stores.
  const options = choice[1]
    .split(choice[1].includes("|") ? "|" : ",")
    .map((option) => option.trim());
  return options.every(Boolean) && new Set(options).size === options.length
    ? `choice(${options.join("|")})`
    : null;
}

/** The text of a cell, for names, types, descriptions and sources. */
function textOf(cell: SheetCell | null) {
  if (!cell || cell.type === "error" || cell.type === "formula") return "";
  return typeof cell.value === "boolean"
    ? String(cell.value).toUpperCase()
    : String(cell.value);
}

/** A cell as a value of a type: undefined when empty, or why it is not one. */
export function cellValue(
  type: string,
  cell: SheetCell | null,
  decimalComma = false,
): { value?: Json; error?: "invalid" | "error" | "formula" } {
  if (!cell) return {};
  if (cell.type === "error") return { error: "error" };
  if (cell.type === "formula") return { error: "formula" };
  const kind = baseType(type);
  let value: Json | undefined;
  if (kind === "number")
    value =
      cell.type === "number"
        ? cell.value
        : cell.type === "text"
          ? parseNumber(cell.value, decimalComma)
          : undefined;
  else if (kind === "boolean")
    value =
      cell.type === "boolean"
        ? cell.value
        : cell.type === "text" && /^\s*(true|false)\s*$/i.test(cell.value)
          ? cell.value.trim().toLowerCase() === "true"
          : undefined;
  else if (kind === "date")
    value =
      cell.type === "date" || cell.type === "text"
        ? cell.value.trim()
        : undefined;
  else if (kind === "list")
    value =
      cell.type === "text"
        ? parseList(cell.value, type, decimalComma)
        : cell.type === "number"
          ? [type === "list<number>" ? cell.value : String(cell.value)]
          : cell.type === "date" && type === "list<text>"
            ? [cell.value]
            : undefined;
  else {
    value =
      cell.type === "text" && cell.value === EMPTY_TEXT ? "" : textOf(cell);
    if (kind === "choice") value = value.trim();
  }
  return value !== undefined && validValue(type, value)
    ? { value }
    : { error: "invalid" };
}

/** Where an issue is, as its messages say it. */
export function issueLocation(
  issue: Omit<ImportIssue, "message">,
  t: Translate,
) {
  if (issue.row === undefined) return "";
  return issue.sheet === undefined
    ? fill(t("importRow"), { row: issue.row })
    : fill(t("importSheetRow"), { sheet: issue.sheet, row: issue.row });
}

/**
 * Read the variable tables of a file. The first non-empty row of a sheet is its
 * header; sheets without a `name` column are ignored. Environment columns are
 * named after an environment of the instance or of the current declarations.
 */
export function readTables(
  tables: { name?: string; rows: (SheetCell | null)[][] }[],
  current: Declarations,
  environments: string[],
  t: Translate,
  decimalComma = false,
): ImportFile {
  const file: ImportFile = {
    variables: [],
    errors: [],
    sheets: [],
    ignoredSheets: [],
    ignoredColumns: [],
  };
  const known = exportEnvironments(current, environments);
  const seen = new Map<string, Omit<ImportIssue, "message">>();
  let tablesFound = false;
  for (const table of tables) {
    const start = table.rows.findIndex((row) => row.some(Boolean));
    const headers = (table.rows[start] || []).map((cell) =>
      textOf(cell).trim(),
    );
    if (!headers.some((header) => header.toLowerCase() === "name")) {
      if (table.name !== undefined) file.ignoredSheets.push(table.name);
      continue;
    }
    tablesFound = true;
    if (table.name !== undefined) file.sheets.push(table.name);
    const columns: Column[] = [];
    headers.forEach((header, i) => {
      const lower = header.toLowerCase();
      const id = lower.startsWith("env:") ? header.slice(4).trim() : header;
      const environment = RESERVED.has(lower)
        ? undefined
        : known.includes(id)
          ? id
          : known.find((item) => item.toLowerCase() === id.toLowerCase());
      const column: Column | undefined = RESERVED.has(lower)
        ? { header, field: lower }
        : environment !== undefined
          ? { header, environment }
          : undefined;
      if (!column) {
        if (header && !file.ignoredColumns.includes(header))
          file.ignoredColumns.push(header);
        return;
      }
      if (
        columns.some(
          (other) =>
            other &&
            (column.field
              ? other.field === column.field
              : other.environment === column.environment),
        )
      )
        file.errors.push({
          sheet: table.name,
          row: start + 1,
          message: fill(t("importDuplicateColumn"), { column: header }),
        });
      else columns[i] = column;
    });
    const at = (row: (SheetCell | null)[], field: string) => {
      const index = columns.findIndex((column) => column?.field === field);
      return index < 0 ? undefined : (row[index] ?? null);
    };
    table.rows.slice(start + 1).forEach((row, offset) => {
      if (!columns.some((column, i) => column && row[i])) return;
      const where = { sheet: table.name, row: start + offset + 2 };
      const error = (key: Parameters<Translate>[0], values = {}) =>
        file.errors.push({ ...where, message: fill(t(key), values) });
      const name = textOf(at(row, "name") ?? null).trim();
      if (!name) return error("importMissingName");
      const invalid = variableNameError(name, [], t);
      if (invalid) return error("importInvalidName", { name, error: invalid });
      const previous = seen.get(name);
      if (previous)
        return error("importDuplicateName", {
          name,
          location: issueLocation(previous, t),
        });
      seen.set(name, where);
      const variable: ImportedVariable = {
        name,
        ...where,
        environments: {},
        values: [],
      };
      const typeCell = at(row, "type");
      if (typeCell) {
        const type = normalizedType(textOf(typeCell));
        if (!type)
          return error("importUnknownType", { name, type: textOf(typeCell) });
        variable.type = type;
      }
      const type =
        variable.type ??
        (Object.hasOwn(current, name) ? current[name].type : undefined);
      if (!type) return error("importMissingType", { name });
      const description = at(row, "description");
      if (description !== undefined)
        variable.description = textOf(description).trim();
      const source = SOURCE_COLUMNS.map((field) => at(row, field));
      if (source.some((cell) => cell !== undefined)) {
        const [node, port, column] = source.map((cell) =>
          textOf(cell ?? null).trim(),
        );
        if (node || port || column) {
          if (!node || !column) return error("importSourceRequired", { name });
          variable.from = { node, ...(port ? { port } : {}), column };
        } else variable.from = null;
      }
      const before = Object.hasOwn(current, name) ? current[name] : undefined;
      columns.forEach((column, i) => {
        if (column?.environment === undefined && column?.field !== "default")
          return;
        const cell = row[i] ?? null;
        const parsed = cellValue(type, cell, decimalComma);
        if (cell) variable.values.push(column.header);
        const kept =
          column.field === "default"
            ? before?.default
            : before?.environments?.[column.environment!];
        // Only a value the file leaves as it is keeps its exact integer.
        if (hasUnsafeInteger(parsed.value) && !sameValue(parsed.value, kept))
          error("importUnsafeInteger", {
            column: column.header,
            value: shownCell(cell!),
            limit: Number.MAX_SAFE_INTEGER,
          });
        else if (parsed.error)
          error(
            parsed.error === "error"
              ? "importCellError"
              : parsed.error === "formula"
                ? "importFormula"
                : "importInvalidValue",
            { column: column.header, type, value: cell ? shownCell(cell) : "" },
          );
        const value = parsed.value === undefined ? null : parsed.value;
        if (column.field === "default") variable.default = value;
        else variable.environments[column.environment!] = value;
      });
      file.variables.push(variable);
    });
  }
  if (!tablesFound) file.errors.push({ message: t("importNoNameColumn") });
  return file;
}

export type ImportStatus = "added" | "changed" | "unchanged";

/** What importing a file does to one variable. */
export type ImportChange = ImportPlan["changes"][number];

export interface ImportPlan {
  /** The declarations to write: added and changed variables. */
  updates: Declarations;
  changes: {
    name: string;
    status: ImportStatus;
    fields: string[];
    before?: Declaration;
    after: Declaration;
  }[];
  /** Current variables that the file does not list. */
  missing: string[];
  errors: ImportIssue[];
  warnings: ImportIssue[];
}

/** A declaration with an imported row applied: absent columns keep their values. */
function merge(before: Declaration | undefined, row: ImportedVariable) {
  const after: Declaration = before
    ? structuredClone(before)
    : { type: row.type! };
  if (row.type) after.type = row.type;
  if (row.description !== undefined) {
    if (row.description) after.description = row.description;
    else delete after.description;
  }
  if (row.from !== undefined) {
    if (row.from) after.from = row.from;
    else delete after.from;
  }
  if (after.from) {
    delete after.default;
    delete after.environments;
    return after;
  }
  if (row.default !== undefined) {
    if (row.default === null) delete after.default;
    else after.default = row.default;
  }
  const values = { ...after.environments };
  for (const [environment, value] of Object.entries(row.environments))
    if (value === null) delete values[environment];
    else values[environment] = value;
  if (Object.keys(values).length) after.environments = values;
  else delete after.environments;
  return after;
}

/** The fields that differ between two declarations: type, description, source, default or an environment. */
function changedFields(before: Declaration, after: Declaration) {
  const fields: string[] = [];
  if (before.type !== after.type) fields.push("type");
  if ((before.description ?? "") !== (after.description ?? ""))
    fields.push("description");
  if (!same(before.from, after.from)) fields.push("source");
  if (!same(before.default, after.default)) fields.push("default");
  const environments = new Set([
    ...Object.keys(before.environments || {}),
    ...Object.keys(after.environments || {}),
  ]);
  for (const environment of environments)
    if (
      !same(
        before.environments?.[environment],
        after.environments?.[environment],
      )
    )
      fields.push(environment);
  return fields;
}

/** What importing a file changes in the current declarations. */
export function planImport(
  current: Declarations,
  file: ImportFile,
  t: Translate,
): ImportPlan {
  const listed = new Set(file.variables.map((row) => row.name));
  const plan: ImportPlan = {
    updates: {},
    changes: [],
    missing: Object.keys(current).filter((name) => !listed.has(name)),
    errors: [...file.errors],
    warnings: [],
  };
  for (const row of file.variables) {
    const before = Object.hasOwn(current, row.name)
      ? current[row.name]
      : undefined;
    const after = merge(before, row);
    const where = { sheet: row.sheet, row: row.row };
    if (after.from && row.values.length)
      plan.errors.push({
        ...where,
        message: fill(t("importComputedValues"), { name: row.name }),
      });
    // Values the file does not set must still match a new type.
    const kept = Object.entries(after.environments || {}).filter(
      ([environment]) => !(environment in row.environments),
    );
    if (row.default === undefined && "default" in after)
      kept.unshift(["default", after.default!]);
    for (const [column, value] of kept)
      if (!validValue(after.type, value))
        plan.errors.push({
          ...where,
          message: fill(t("importKeptValue"), {
            name: row.name,
            column,
            type: after.type,
          }),
        });
    if (!before && looksSecret(row.name))
      plan.warnings.push({
        ...where,
        message: `${row.name}: ${t("secretVariableWarning")}`,
      });
    const fields = before ? changedFields(before, after) : [];
    const status: ImportStatus = !before
      ? "added"
      : fields.length
        ? "changed"
        : "unchanged";
    plan.changes.push({ name: row.name, status, fields, before, after });
    if (status !== "unchanged") plan.updates[row.name] = after;
  }
  return plan;
}

/** Read a CSV or XLSX file into variable rows. */
export async function readVariablesFile(
  file: { name: string; arrayBuffer(): Promise<ArrayBuffer> },
  current: Declarations,
  environments: string[],
  t: Translate,
) {
  const data = new Uint8Array(await file.arrayBuffer());
  const extension = file.name.toLowerCase().split(".").pop();
  if (extension === "xlsx") {
    const sheets: Sheet[] = await readXlsx(data);
    return readTables(sheets, current, environments, t);
  }
  const { sheet, delimiter } = csvSheet(decodeText(data));
  return readTables(
    [sheet],
    current,
    environments,
    t,
    // Semicolon-separated files come from locales that write 1,5 for 1.5.
    delimiter === ";",
  );
}

/** The cells of CSV text, without the formula escapes of `variablesCsv`. */
export function csvSheet(text: string) {
  const { rows, delimiter } = parseCsv(text);
  const sheet = {
    rows: rows.map((row) =>
      row.map((value): SheetCell | null =>
        value === "" ? null : { type: "text", value: unescapeFormula(value) },
      ),
    ),
  };
  return { sheet, delimiter };
}
