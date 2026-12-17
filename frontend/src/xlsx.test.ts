import { describe, expect, it, vi } from "vitest";
import { formatCsv, parseCsv, unescapeFormula } from "./csv";
import { columnName, readXlsx, writeXlsx } from "./xlsx";
import { readZip, writeZip } from "./zip";

const encoder = new TextEncoder();

describe("CSV", () => {
  it("reads quoted fields, line breaks and the delimiter of the header", () => {
    expect(parseCsv('\ufeffname;value\r\na;"x;""y""\nz"\r\nb;1,5\r\n')).toEqual(
      {
        delimiter: ";",
        rows: [
          ["name", "value"],
          ["a", 'x;"y"\nz'],
          ["b", "1,5"],
        ],
      },
    );
    expect(parseCsv("a\tb\n1\t2").rows).toEqual([
      ["a", "b"],
      ["1", "2"],
    ]);
  });

  it("reads a quote inside an unquoted field as text, as spreadsheets do", () => {
    expect(
      parseCsv('name,description\nx,Size 5" screen\ny,"a ""b"""\n'),
    ).toEqual({
      delimiter: ",",
      rows: [
        ["name", "description"],
        ["x", 'Size 5" screen'],
        ["y", 'a "b"'],
      ],
    });
  });

  it("writes text that reads back the same", () => {
    const rows = [
      ["name", "list", "text"],
      ["a", "x\ny", ' padded "quoted", '],
      ["b", "", '""'],
    ];
    expect(parseCsv(formatCsv(rows)).rows).toEqual(rows);
  });

  it("escapes fields that spreadsheets would run as formulas", () => {
    const fields = [
      "=1+1",
      "+cmd",
      "-2+3",
      "@SUM(A1)",
      "\tx",
      "'=x",
      "-5",
      "+1.5e3",
      "a=b",
    ];
    const written = formatCsv([fields]);
    expect(written).toBe(
      `'=1+1,'+cmd,'-2+3,'@SUM(A1),"'\tx",''=x,-5,+1.5e3,a=b\r\n`,
    );
    expect(parseCsv(written).rows[0].map(unescapeFormula)).toEqual(fields);
  });

  it("quotes fields that semicolon or tab separated spreadsheets would split", () => {
    const fields = ["x;=cmd", ";=1+1", "a\t=b"];
    const written = formatCsv([fields]);
    expect(written).toBe(`"x;=cmd",";=1+1","a\t=b"\r\n`);
    expect(parseCsv(written).rows[0]).toEqual(fields);
  });
});

describe("XLSX", () => {
  it("names columns", () => {
    expect([0, 25, 26, 701, 702].map(columnName)).toEqual([
      "A",
      "Z",
      "AA",
      "ZZ",
      "AAA",
    ]);
  });

  it("reads back the values it writes, on every sheet", async () => {
    const data = await writeXlsx([
      {
        name: "Values & more",
        rows: [
          [{ value: "name" }, { value: "value" }],
          [{ value: "text" }, { value: '<a & "b">\n_x000D_ \u0001' }],
          [{ value: "number" }, { value: -1.25 }],
          [{ value: "boolean" }, { value: false }],
          [{ value: "date" }, { value: { date: "2026-10-01" } }],
          [null, { value: "after a hole", style: { bold: true } }],
        ],
        widths: [10, 30],
        freeze: { rows: 1, columns: 1 },
        filter: true,
        validations: [{ range: "B2:B3", list: ["a", "b"], strict: true }],
      },
      { name: "Second", rows: [[], [{ value: "below" }]] },
    ]);
    const sheets = await readXlsx(data);
    expect(sheets.map((sheet) => sheet.name)).toEqual([
      "Values & more",
      "Second",
    ]);
    expect(sheets[0].rows).toEqual([
      [
        { type: "text", value: "name" },
        { type: "text", value: "value" },
      ],
      [
        { type: "text", value: "text" },
        { type: "text", value: '<a & "b">\n_x000D_ \u0001' },
      ],
      [
        { type: "text", value: "number" },
        { type: "number", value: -1.25 },
      ],
      [
        { type: "text", value: "boolean" },
        { type: "boolean", value: false },
      ],
      [
        { type: "text", value: "date" },
        { type: "date", value: "2026-10-01" },
      ],
      [null, { type: "text", value: "after a hole" }],
    ]);
    expect(sheets[1].rows).toEqual([[], [{ type: "text", value: "below" }]]);
  });

  it("writes a workbook whose parts declare the formatting", async () => {
    const files = await readZip(
      await writeXlsx([
        {
          name: "Sheet",
          rows: [[{ value: "a", style: { fill: "#1f2937", bold: true } }]],
          freeze: { rows: 1, columns: 1 },
          filter: true,
          validations: [{ range: "A2:A9", list: ["x", "y"], strict: false }],
        },
      ]),
    );
    const text = (name: string) => new TextDecoder().decode(files.get(name));
    expect([...files.keys()]).toContain("[Content_Types].xml");
    expect(text("xl/workbook.xml")).toContain(
      `<definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">'Sheet'!$A$1:$A$1</definedName>`,
    );
    const sheet = text("xl/worksheets/sheet1.xml");
    expect(sheet).toContain('state="frozen"');
    expect(sheet).toContain('<autoFilter ref="A1:A1"/>');
    expect(sheet).toContain('showErrorMessage="0" sqref="A2:A9"');
    expect(text("xl/styles.xml")).toContain('<fgColor rgb="FF1F2937"/>');
  });

  it("reads workbooks written by spreadsheet applications", async () => {
    const part = (name: string, xml: string) => ({
      name,
      data: encoder.encode(xml),
    });
    const main =
      'xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"';
    const relationships =
      "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
    // Stored entries, prefixed elements, rich and inline strings, cached
    // formula results, date formats and the 1904 date system.
    vi.stubGlobal("CompressionStream", undefined);
    const data = await writeZip([
      part(
        "_rels/.rels",
        `<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r" Type="${relationships}/officeDocument" Target="/book/main.xml"/></Relationships>`,
      ),
      part(
        "book/main.xml",
        `<x:workbook ${main} xmlns:r="${relationships}"><x:workbookPr date1904="1"/><x:sheets><x:sheet name="Data" sheetId="7" r:id="s1"/><x:sheet name="Chart" sheetId="8" r:id="c1"/></x:sheets></x:workbook>`,
      ),
      part(
        "book/_rels/main.xml.rels",
        `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="s1" Type="${relationships}/worksheet" Target="sheets/one.xml"/><Relationship Id="c1" Type="${relationships}/chartsheet" Target="sheets/chart.xml"/><Relationship Id="t" Type="${relationships}/sharedStrings" Target="../book/strings.xml"/><Relationship Id="y" Type="${relationships}/styles" Target="styles.xml"/></Relationships>`,
      ),
      part(
        "book/strings.xml",
        `<x:sst ${main}><x:si><x:t>plain</x:t></x:si><x:si><x:r><x:rPr><x:b/></x:rPr><x:t xml:space="preserve">rich </x:t></x:r><x:r><x:t>text</x:t></x:r><x:rPh><x:t>ignored</x:t></x:rPh></x:si><x:si><x:t>line_x000D_&#10;break</x:t></x:si></x:sst>`,
      ),
      part(
        "book/styles.xml",
        `<x:styleSheet ${main}><x:numFmts><x:numFmt numFmtId="170" formatCode="[$-40C]dd/mm/yyyy;@"/><x:numFmt numFmtId="171" formatCode="#,##0.00 &quot;days&quot;"/></x:numFmts><x:cellXfs><x:xf numFmtId="0"/><x:xf numFmtId="170"/><x:xf numFmtId="171"/><x:xf numFmtId="14"/></x:cellXfs></x:styleSheet>`,
      ),
      part(
        "book/sheets/one.xml",
        `<x:worksheet ${main}><x:sheetData>` +
          `<x:row r="2"><x:c r="B2" t="s"><x:v>0</x:v></x:c><x:c r="C2" t="s"><x:v>1</x:v></x:c><x:c r="D2" t="s"><x:v>2</x:v></x:c></x:row>` +
          `<x:row r="3"><x:c r="A3" t="inlineStr"><x:is><x:t>inline</x:t></x:is></x:c><x:c t="str"><x:f>A3&amp;"!"</x:f><x:v>inline!</x:v></x:c><x:c t="b"><x:v>1</x:v></x:c><x:c t="e"><x:v>#REF!</x:v></x:c><x:c><x:f>SUM(A1)</x:f></x:c><x:c><x:f>A1*2</x:f><x:v></x:v></x:c><x:c t="str"><x:f>""</x:f><x:v></x:v></x:c></x:row>` +
          `<x:row r="4"><x:c r="A4" s="1"><x:v>0</x:v></x:c><x:c r="B4" s="2"><x:v>12.5</x:v></x:c><x:c r="C4" s="3"><x:v>1.5</x:v></x:c><x:c r="D4" t="d"><x:v>2026-10-01T00:00:00Z</x:v></x:c></x:row>` +
          `</x:sheetData></x:worksheet>`,
      ),
    ]);
    const [sheet, ...others] = await readXlsx(data);
    expect(others).toEqual([]);
    expect(sheet.name).toBe("Data");
    expect(sheet.rows).toEqual([
      [],
      [
        null,
        { type: "text", value: "plain" },
        { type: "text", value: "rich text" },
        { type: "text", value: "line\r\nbreak" },
      ],
      [
        { type: "text", value: "inline" },
        { type: "text", value: "inline!" },
        { type: "boolean", value: true },
        { type: "error", value: "#REF!" },
        { type: "formula", value: "SUM(A1)" },
        { type: "formula", value: "A1*2" },
        // Last, an empty text result: an empty cell, so the row ends here.
      ],
      [
        { type: "date", value: "1904-01-01" },
        { type: "number", value: 12.5 },
        { type: "date", value: "1904-01-02T12:00:00" },
        { type: "date", value: "2026-10-01" },
      ],
    ]);
  });

  it("escapes carriage returns, which XML readers turn into line feeds", async () => {
    const data = await writeXlsx([
      { name: "Sheet", rows: [[{ value: "a\r\nb" }]] },
    ]);
    const strings = new TextDecoder().decode(
      (await readZip(data)).get("xl/sharedStrings.xml"),
    );
    expect(strings).toContain("a_x000D_\nb");
    expect((await readXlsx(data))[0].rows).toEqual([
      [{ type: "text", value: "a\r\nb" }],
    ]);
  });

  it("refuses files that are not workbooks", async () => {
    await expect(readXlsx(encoder.encode("name,type"))).rejects.toThrow(
      "Not a ZIP archive",
    );
    await expect(
      readXlsx(await writeZip([{ name: "a.txt", data: encoder.encode("a") }])),
    ).rejects.toThrow("Not an XLSX workbook");
  });
});
