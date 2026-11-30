/** Delimited text files, quoted as RFC 4180 describes. */

const DELIMITERS = [",", ";", "\t"];

/** The delimiter used most often outside quotes on the first line, else a comma. */
function guessDelimiter(text: string) {
  const counts = new Map(DELIMITERS.map((d) => [d, 0]));
  let quoted = false;
  for (const char of text) {
    if (char === '"') quoted = !quoted;
    else if (!quoted && (char === "\n" || char === "\r")) break;
    else if (!quoted && counts.has(char))
      counts.set(char, counts.get(char)! + 1);
  }
  return [...counts].reduce((best, item) =>
    item[1] > best[1] ? item : best,
  )[0];
}

/** Rows of delimited text, and their delimiter: a comma, a semicolon or a tab. */
export function parseCsv(text: string) {
  if (text.startsWith("\ufeff")) text = text.slice(1);
  const delimiter = guessDelimiter(text);
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (quoted) {
      if (char !== '"') field += char;
      else if (text[i + 1] === '"') {
        field += '"';
        i++;
      } else quoted = false;
    } else if (char === '"') quoted = true;
    else if (char === delimiter) {
      row.push(field);
      field = "";
    } else if (char === "\n" || char === "\r") {
      if (char === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else field += char;
  }
  if (field !== "" || row.length) {
    row.push(field);
    rows.push(row);
  }
  return { rows, delimiter };
}

/** Comma-separated text with CRLF line breaks, quoting fields when needed. */
export function formatCsv(rows: string[][]) {
  return rows
    .map((row) =>
      row
        .map((field) =>
          /[",\r\n]/.test(field) || /^\s|\s$/.test(field)
            ? `"${field.replaceAll('"', '""')}"`
            : field,
        )
        .join(","),
    )
    .join("\r\n")
    .concat("\r\n");
}

/** Text of a file in UTF-8, or in Windows-1252 as older spreadsheet exports write it. */
export function decodeText(data: Uint8Array) {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(data);
  } catch {
    return new TextDecoder("windows-1252").decode(data);
  }
}
