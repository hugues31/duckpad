/**
 * Spreadsheet (XLSX) files: a reader of the cell values of every worksheet and
 * a writer of formatted worksheets. Neither evaluates formulas: the reader
 * takes the value a spreadsheet application calculated and saved.
 */
import { readZip, writeZip } from "./zip";

/** A cell value read from a workbook; empty cells are null. */
export type SheetCell =
  | { type: "text"; value: string }
  | { type: "number"; value: number }
  | { type: "boolean"; value: boolean }
  /** An ISO date, followed by its time when it has one: `2026-10-01T08:30:00`. */
  | { type: "date"; value: string }
  /** An error value such as `#REF!`. */
  | { type: "error"; value: string }
  /** A formula saved without its calculated value. */
  | { type: "formula"; value: string };

export interface Sheet {
  name: string;
  rows: (SheetCell | null)[][];
}

/** A value written to a cell; dates are ISO strings such as `2026-10-01`. */
export type CellValue = string | number | boolean | { date: string };

export interface CellStyle {
  bold?: boolean;
  italic?: boolean;
  /** Colors are `#rrggbb`. */
  color?: string;
  font?: string;
  size?: number;
  fill?: string;
  wrap?: boolean;
  horizontal?: "left" | "center" | "right";
  vertical?: "top" | "center";
  /** The color of a thin bottom border. */
  border?: string;
}

export interface WriteCell {
  value?: CellValue;
  style?: CellStyle;
}

export interface WriteSheet {
  name: string;
  rows: (WriteCell | null)[][];
  /** Column widths, in characters. */
  widths?: number[];
  /** Row heights in points, by row index. */
  heights?: Record<number, number>;
  /** Rows and columns that stay in view while scrolling. */
  freeze?: { rows: number; columns: number };
  /** Add filter buttons to the first row. */
  filter?: boolean;
  /** Drop-down lists of values; `strict` refuses other values. */
  validations?: { range: string; list: string[]; strict: boolean }[];
  /** Print in landscape, scaled down to the width of one page. */
  landscape?: boolean;
}

const MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
const RELATIONSHIPS =
  "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
const PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships";
const HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n';
/** Workbook built-in number formats that show dates or times. */
const DATE_FORMATS = new Set([
  14, 15, 16, 17, 18, 19, 20, 21, 22, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36,
  45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58,
]);
const DAY = 86400000;

/** Column letters of a zero-based index: 0 → A, 26 → AA. */
export function columnName(index: number) {
  let name = "";
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26))
    name = String.fromCharCode(65 + ((n - 1) % 26)) + name;
  return name;
}

/** Zero-based column index of a cell reference such as `AB12`. */
function columnIndex(reference: string) {
  let index = 0;
  for (const char of reference.toUpperCase()) {
    const code = char.charCodeAt(0);
    if (code < 65 || code > 90) break;
    index = index * 26 + code - 64;
  }
  return index - 1;
}

// --- Reading -------------------------------------------------------------

interface XmlElement {
  name: string;
  attributes: Record<string, string>;
  children: XmlElement[];
  /** The text directly inside the element, without its children's. */
  text: string;
}

const ENTITIES: Record<string, string> = {
  lt: "<",
  gt: ">",
  amp: "&",
  quot: '"',
  apos: "'",
};

function decodeEntities(text: string) {
  return text.replace(/&(#x[0-9a-fA-F]+|#\d+|\w+);/g, (match, code: string) => {
    if (code[0] !== "#") return ENTITIES[code] ?? match;
    try {
      return String.fromCodePoint(
        code[1] === "x" ? parseInt(code.slice(2), 16) : parseInt(code.slice(1)),
      );
    } catch {
      return match;
    }
  });
}

/** Characters that OOXML escapes as `_xHHHH_` in text. */
const unescapeText = (text: string) =>
  text.replace(/_x([0-9A-Fa-f]{4})_/g, (_, hex: string) =>
    String.fromCharCode(parseInt(hex, 16)),
  );

const localName = (name: string) => name.slice(name.indexOf(":") + 1);

const TOKEN =
  /<!--[\s\S]*?-->|<\?[\s\S]*?\?>|<!\[CDATA\[([\s\S]*?)\]\]>|<![^>]*>|<(\/?)([A-Za-z_][^\s/>]*)((?:\s+[^\s=/>]+\s*=\s*(?:"[^"]*"|'[^']*'))*)\s*(\/?)>/g;
const ATTRIBUTE = /([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;

/** A small non-validating XML parser: elements by local name, attributes and text. */
function parseXml(text: string): XmlElement {
  const root: XmlElement = { name: "", attributes: {}, children: [], text: "" };
  const stack = [root];
  let last = 0;
  for (const match of text.matchAll(TOKEN)) {
    const current = stack.at(-1)!;
    current.text += decodeEntities(text.slice(last, match.index));
    last = match.index + match[0].length;
    if (match[1] !== undefined) current.text += match[1];
    if (!match[3]) continue;
    if (match[2]) {
      if (stack.length > 1) stack.pop();
      continue;
    }
    const element: XmlElement = {
      name: localName(match[3]),
      attributes: {},
      children: [],
      text: "",
    };
    for (const attribute of match[4].matchAll(ATTRIBUTE))
      element.attributes[attribute[1]] = decodeEntities(
        attribute[2] ?? attribute[3],
      );
    current.children.push(element);
    if (!match[5]) stack.push(element);
  }
  return root.children[0] ?? root;
}

/** An attribute by its local name, whatever its namespace prefix. */
function attribute(element: XmlElement | undefined, name: string) {
  if (!element) return "";
  for (const [key, value] of Object.entries(element.attributes))
    if (key === name || key.endsWith(":" + name)) return value;
  return "";
}

const children = (element: XmlElement | undefined, name: string) =>
  element?.children.filter((child) => child.name === name) ?? [];
const child = (element: XmlElement | undefined, name: string) =>
  element?.children.find((item) => item.name === name);

/** The text of a shared or inline string, without phonetic guides. */
const richText = (element: XmlElement) =>
  unescapeText(
    element.children
      .map((item) =>
        item.name === "t"
          ? item.text
          : item.name === "r"
            ? children(item, "t")
                .map((t) => t.text)
                .join("")
            : "",
      )
      .join(""),
  );

/** Resolve a relationship target against the folder of its source part. */
function resolvePath(folder: string, target: string) {
  const parts = target.startsWith("/") ? [] : folder.split("/").filter(Boolean);
  for (const part of target.split("/")) {
    if (part === "..") parts.pop();
    else if (part && part !== ".") parts.push(part);
  }
  return parts.join("/");
}

/** Whether a custom number format shows a date or a time. */
function isDateFormat(code: string) {
  const bare = code.split(";")[0].replace(/"[^"]*"|\[[^\]]*\]|\\.|_.|\*./g, "");
  return /[dmyhs]/i.test(bare);
}

/** The ISO date (and time) of a workbook date serial. */
function serialDate(serial: number, date1904: boolean) {
  const days = Math.floor(serial);
  const seconds = Math.round((serial - days) * 86400);
  // The 1900 system counts a 29 February 1900 that never existed.
  const epoch = date1904
    ? Date.UTC(1904, 0, 1)
    : days < 60
      ? Date.UTC(1899, 11, 31)
      : Date.UTC(1899, 11, 30);
  const iso = new Date(epoch + days * DAY + seconds * 1000).toISOString();
  return seconds % 86400 === 0 ? iso.slice(0, 10) : iso.slice(0, 19);
}

/** The date serial of an ISO date, or null before 1 March 1900. */
function dateSerial(iso: string) {
  const time = Date.parse(iso.slice(0, 10) + "T00:00:00Z");
  if (Number.isNaN(time) || time < Date.UTC(1900, 2, 1)) return null;
  return Math.round((time - Date.UTC(1899, 11, 30)) / DAY);
}

function readCell(
  cell: XmlElement,
  strings: string[],
  dates: boolean[],
  date1904: boolean,
): SheetCell | null {
  const type = attribute(cell, "t") || "n";
  const formula = child(cell, "f");
  const text = (value: string): SheetCell | null =>
    value === "" ? null : { type: "text", value };
  if (type === "inlineStr") {
    const inline = child(cell, "is");
    return inline ? text(richText(inline)) : null;
  }
  const raw = child(cell, "v")?.text;
  // Only a text result can be empty: an empty value is a formula never calculated.
  if (raw === undefined || (type !== "str" && raw.trim() === ""))
    return formula ? { type: "formula", value: formula.text } : null;
  switch (type) {
    case "s":
      return text(strings[Number(raw)] ?? "");
    case "str":
      return text(unescapeText(raw));
    case "b":
      return { type: "boolean", value: raw.trim() === "1" };
    case "e":
      return { type: "error", value: raw.trim() };
    case "d": {
      const value = raw.trim().replace(/T00:00(:00(\.0+)?)?Z?$/, "");
      return { type: "date", value: value.replace(/Z$/, "") };
    }
    default: {
      const value = Number(raw);
      if (raw.trim() === "" || !Number.isFinite(value)) return null;
      return dates[Number(attribute(cell, "s") || 0)]
        ? { type: "date", value: serialDate(value, date1904) }
        : { type: "number", value };
    }
  }
}

function sheetRows(
  sheet: XmlElement,
  strings: string[],
  dates: boolean[],
  date1904: boolean,
) {
  const rows: (SheetCell | null)[][] = [];
  let next = 0;
  for (const row of children(child(sheet, "sheetData"), "row")) {
    const index = attribute(row, "r") ? Number(attribute(row, "r")) - 1 : next;
    next = index + 1;
    if (!Number.isInteger(index) || index < 0 || index > 1048575) continue;
    const cells: (SheetCell | null)[] = [];
    let column = 0;
    for (const cell of children(row, "c")) {
      const reference = attribute(cell, "r");
      if (reference) column = columnIndex(reference);
      const value = readCell(cell, strings, dates, date1904);
      if (value && column >= 0 && column < 16384) cells[column] = value;
      column++;
    }
    rows[index] = Array.from(cells, (value) => value ?? null);
  }
  return Array.from(rows, (row) => row ?? []);
}

/** The worksheets of an XLSX workbook, in order, with their cell values. */
export async function readXlsx(data: Uint8Array): Promise<Sheet[]> {
  const files = await readZip(data);
  const decoder = new TextDecoder();
  const read = (path: string) => {
    const bytes = files.get(path);
    return bytes ? parseXml(decoder.decode(bytes)) : undefined;
  };
  const relationships = (path: string) => {
    const folder = path.slice(0, path.lastIndexOf("/") + 1);
    const file = path.slice(folder.length);
    return children(read(`${folder}_rels/${file}.rels`), "Relationship").map(
      (link) => ({
        id: attribute(link, "Id"),
        type: attribute(link, "Type"),
        target: resolvePath(folder, attribute(link, "Target")),
      }),
    );
  };
  const workbookPath =
    relationships("").find((link) => link.type.endsWith("/officeDocument"))
      ?.target ?? "xl/workbook.xml";
  const workbook = read(workbookPath);
  if (workbook?.name !== "workbook") throw new Error("Not an XLSX workbook");
  const links = relationships(workbookPath);
  const part = (type: string) => {
    const target = links.find((link) => link.type.endsWith(type))?.target;
    return target ? read(target) : undefined;
  };
  const strings = children(part("/sharedStrings"), "si").map(richText);
  const styles = part("/styles");
  const formats = new Map(
    children(child(styles, "numFmts"), "numFmt").map((format) => [
      Number(attribute(format, "numFmtId")),
      attribute(format, "formatCode"),
    ]),
  );
  const dates = children(child(styles, "cellXfs"), "xf").map((style) => {
    const id = Number(attribute(style, "numFmtId") || 0);
    return DATE_FORMATS.has(id) || isDateFormat(formats.get(id) ?? "");
  });
  const date1904 = ["1", "true"].includes(
    attribute(child(workbook, "workbookPr"), "date1904"),
  );
  const sheets: Sheet[] = [];
  for (const sheet of children(child(workbook, "sheets"), "sheet")) {
    const link = links.find((item) => item.id === attribute(sheet, "id"));
    const content = link?.type.endsWith("/worksheet") && read(link.target);
    if (content)
      sheets.push({
        name: attribute(sheet, "name"),
        rows: sheetRows(content, strings, dates, date1904),
      });
  }
  return sheets;
}

// --- Writing -------------------------------------------------------------

/** Text for XML, with the characters XML 1.0 cannot hold escaped as OOXML does. */
function escapeXml(text: string) {
  return Array.from(text.replace(/_(x[0-9A-Fa-f]{4}_)/g, "_x005F_$1"), (c) => {
    const code = c.charCodeAt(0);
    if (
      // XML parsers turn a raw carriage return into a line feed.
      (code < 32 && code !== 9 && code !== 10) ||
      code === 0xfffe ||
      code === 0xffff
    )
      return `_x${code.toString(16).toUpperCase().padStart(4, "0")}_`;
    return c === "&"
      ? "&amp;"
      : c === "<"
        ? "&lt;"
        : c === ">"
          ? "&gt;"
          : c === '"'
            ? "&quot;"
            : c;
  }).join("");
}

const argb = (color: string) => "FF" + color.replace("#", "").toUpperCase();

/** The fonts, fills, borders and cell formats of a workbook, each written once. */
class Styles {
  fonts = ['<font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'];
  fills = [
    '<fill><patternFill patternType="none"/></fill>',
    '<fill><patternFill patternType="gray125"/></fill>',
  ];
  borders = ["<border><left/><right/><top/><bottom/><diagonal/></border>"];
  formats = ['<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'];

  private add(list: string[], xml: string) {
    const index = list.indexOf(xml);
    return index < 0 ? list.push(xml) - 1 : index;
  }

  /** The index of a cell format; dates get the `yyyy-mm-dd` number format. */
  format(style: CellStyle = {}, date = false) {
    const font = this.add(
      this.fonts,
      `<font>${style.bold ? "<b/>" : ""}${style.italic ? "<i/>" : ""}` +
        `<sz val="${style.size ?? 11}"/>` +
        (style.color ? `<color rgb="${argb(style.color)}"/>` : "") +
        `<name val="${escapeXml(style.font ?? "Calibri")}"/>` +
        `<family val="${style.font ? 3 : 2}"/></font>`,
    );
    const fill = style.fill
      ? this.add(
          this.fills,
          `<fill><patternFill patternType="solid"><fgColor rgb="${argb(style.fill)}"/><bgColor indexed="64"/></patternFill></fill>`,
        )
      : 0;
    const border = style.border
      ? this.add(
          this.borders,
          `<border><left/><right/><top/><bottom style="thin"><color rgb="${argb(style.border)}"/></bottom><diagonal/></border>`,
        )
      : 0;
    const alignment =
      style.wrap || style.horizontal || style.vertical
        ? "<alignment" +
          (style.horizontal ? ` horizontal="${style.horizontal}"` : "") +
          (style.vertical ? ` vertical="${style.vertical}"` : "") +
          (style.wrap ? ' wrapText="1"' : "") +
          "/>"
        : "";
    const number = date ? 164 : 0;
    const xml =
      `<xf numFmtId="${number}" fontId="${font}" fillId="${fill}" borderId="${border}" xfId="0"` +
      (number ? ' applyNumberFormat="1"' : "") +
      (font ? ' applyFont="1"' : "") +
      (fill ? ' applyFill="1"' : "") +
      (border ? ' applyBorder="1"' : "") +
      (alignment ? ` applyAlignment="1">${alignment}</xf>` : "/>");
    return this.add(this.formats, xml);
  }

  xml() {
    const list = (name: string, items: string[]) =>
      `<${name} count="${items.length}">${items.join("")}</${name}>`;
    return (
      HEAD +
      `<styleSheet xmlns="${MAIN}">` +
      '<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts>' +
      list("fonts", this.fonts) +
      list("fills", this.fills) +
      list("borders", this.borders) +
      '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>' +
      list("cellXfs", this.formats) +
      '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>' +
      "</styleSheet>"
    );
  }
}

/** The shared string table of a workbook. */
class Strings {
  private indexes = new Map<string, number>();
  private count = 0;

  index(text: string) {
    this.count++;
    let index = this.indexes.get(text);
    if (index === undefined) {
      index = this.indexes.size;
      this.indexes.set(text, index);
    }
    return index;
  }

  xml() {
    const items = [...this.indexes.keys()].map(
      (text) => `<si><t xml:space="preserve">${escapeXml(text)}</t></si>`,
    );
    return (
      HEAD +
      `<sst xmlns="${MAIN}" count="${this.count}" uniqueCount="${items.length}">${items.join("")}</sst>`
    );
  }
}

/** The range of the cells written in a sheet, such as `A1:F12`. */
function usedRange(sheet: WriteSheet) {
  const width = Math.max(1, ...sheet.rows.map((row) => row.length));
  return `A1:${columnName(width - 1)}${Math.max(1, sheet.rows.length)}`;
}

function sheetXml(
  sheet: WriteSheet,
  selected: boolean,
  styles: Styles,
  strings: Strings,
) {
  const parts = [
    HEAD,
    `<worksheet xmlns="${MAIN}" xmlns:r="${RELATIONSHIPS}">`,
    sheet.landscape ? '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>' : "",
    `<dimension ref="${usedRange(sheet)}"/>`,
  ];
  const { rows: frozenRows = 0, columns: frozenColumns = 0 } =
    sheet.freeze ?? {};
  let pane = "";
  if (frozenRows || frozenColumns) {
    const corner = `${columnName(frozenColumns)}${frozenRows + 1}`;
    const active =
      frozenRows && frozenColumns
        ? "bottomRight"
        : frozenRows
          ? "bottomLeft"
          : "topRight";
    pane =
      "<pane" +
      (frozenColumns ? ` xSplit="${frozenColumns}"` : "") +
      (frozenRows ? ` ySplit="${frozenRows}"` : "") +
      ` topLeftCell="${corner}" activePane="${active}" state="frozen"/>` +
      `<selection pane="${active}" activeCell="${corner}" sqref="${corner}"/>`;
  }
  parts.push(
    `<sheetViews><sheetView workbookViewId="0"${selected ? ' tabSelected="1"' : ""}>${pane}</sheetView></sheetViews>`,
    '<sheetFormatPr defaultRowHeight="15"/>',
  );
  if (sheet.widths?.length)
    parts.push(
      "<cols>" +
        sheet.widths
          .map(
            (width, i) =>
              `<col min="${i + 1}" max="${i + 1}" width="${width}" customWidth="1"/>`,
          )
          .join("") +
        "</cols>",
    );
  parts.push("<sheetData>");
  sheet.rows.forEach((row, r) => {
    const height = sheet.heights?.[r];
    parts.push(
      `<row r="${r + 1}"${height ? ` ht="${height}" customHeight="1"` : ""}>`,
    );
    row.forEach((cell, c) => {
      if (!cell) return;
      const reference = `${columnName(c)}${r + 1}`;
      let value = cell.value;
      let serial: number | null = null;
      if (typeof value === "object") {
        serial = dateSerial(value.date);
        if (serial === null) value = value.date;
      }
      const format = styles.format(cell.style, serial !== null);
      const style = format ? ` s="${format}"` : "";
      if (serial !== null)
        parts.push(`<c r="${reference}"${style}><v>${serial}</v></c>`);
      else if (value === undefined || value === "")
        parts.push(`<c r="${reference}"${style}/>`);
      else if (typeof value === "number")
        parts.push(`<c r="${reference}"${style}><v>${value}</v></c>`);
      else if (typeof value === "boolean")
        parts.push(
          `<c r="${reference}"${style} t="b"><v>${value ? 1 : 0}</v></c>`,
        );
      else
        parts.push(
          `<c r="${reference}"${style} t="s"><v>${strings.index(String(value))}</v></c>`,
        );
    });
    parts.push("</row>");
  });
  parts.push("</sheetData>");
  if (sheet.filter) parts.push(`<autoFilter ref="${usedRange(sheet)}"/>`);
  if (sheet.validations?.length)
    parts.push(
      `<dataValidations count="${sheet.validations.length}">` +
        sheet.validations
          .map(
            (item) =>
              `<dataValidation type="list" allowBlank="1" showErrorMessage="${item.strict ? 1 : 0}" sqref="${item.range}">` +
              `<formula1>"${escapeXml(item.list.join(","))}"</formula1></dataValidation>`,
          )
          .join("") +
        "</dataValidations>",
    );
  parts.push(
    '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>',
    sheet.landscape
      ? '<pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>'
      : "",
    "</worksheet>",
  );
  return parts.join("");
}

/** An XLSX workbook of formatted worksheets. */
export async function writeXlsx(sheets: WriteSheet[], modified = new Date()) {
  const styles = new Styles();
  const strings = new Strings();
  const encoder = new TextEncoder();
  const worksheets = sheets.map((sheet, i) =>
    sheetXml(sheet, i === 0, styles, strings),
  );
  const filters = sheets
    .map((sheet, i) =>
      sheet.filter
        ? `<definedName name="_xlnm._FilterDatabase" localSheetId="${i}" hidden="1">'${escapeXml(sheet.name.replaceAll("'", "''"))}'!${usedRange(sheet).replace(/([A-Z]+)(\d+)/g, "$$$1$$$2")}</definedName>`
        : "",
    )
    .join("");
  const workbook =
    HEAD +
    `<workbook xmlns="${MAIN}" xmlns:r="${RELATIONSHIPS}"><workbookPr/>` +
    '<bookViews><workbookView activeTab="0"/></bookViews><sheets>' +
    sheets
      .map(
        (sheet, i) =>
          `<sheet name="${escapeXml(sheet.name)}" sheetId="${i + 1}" r:id="rId${i + 1}"/>`,
      )
      .join("") +
    "</sheets>" +
    (filters ? `<definedNames>${filters}</definedNames>` : "") +
    "</workbook>";
  const relationship = (id: string, type: string, target: string) =>
    `<Relationship Id="${id}" Type="${RELATIONSHIPS}/${type}" Target="${target}"/>`;
  const links =
    HEAD +
    `<Relationships xmlns="${PACKAGE}">` +
    sheets
      .map((_, i) =>
        relationship(
          `rId${i + 1}`,
          "worksheet",
          `worksheets/sheet${i + 1}.xml`,
        ),
      )
      .join("") +
    relationship(`rId${sheets.length + 1}`, "styles", "styles.xml") +
    relationship(
      `rId${sheets.length + 2}`,
      "sharedStrings",
      "sharedStrings.xml",
    ) +
    "</Relationships>";
  const override = (part: string, type: string) =>
    `<Override PartName="/${part}" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.${type}+xml"/>`;
  const types =
    HEAD +
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
    '<Default Extension="xml" ContentType="application/xml"/>' +
    override("xl/workbook.xml", "sheet.main") +
    sheets
      .map((_, i) => override(`xl/worksheets/sheet${i + 1}.xml`, "worksheet"))
      .join("") +
    override("xl/styles.xml", "styles") +
    override("xl/sharedStrings.xml", "sharedStrings") +
    "</Types>";
  const root =
    HEAD +
    `<Relationships xmlns="${PACKAGE}">` +
    relationship("rId1", "officeDocument", "xl/workbook.xml") +
    "</Relationships>";
  const files: [string, string][] = [
    ["[Content_Types].xml", types],
    ["_rels/.rels", root],
    ["xl/workbook.xml", workbook],
    ["xl/_rels/workbook.xml.rels", links],
    ...worksheets.map((xml, i): [string, string] => [
      `xl/worksheets/sheet${i + 1}.xml`,
      xml,
    ]),
    ["xl/styles.xml", styles.xml()],
    ["xl/sharedStrings.xml", strings.xml()],
  ];
  return writeZip(
    files.map(([name, xml]) => ({ name, data: encoder.encode(xml) })),
    modified,
  );
}
