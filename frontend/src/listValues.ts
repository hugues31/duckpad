import type { Translate } from "./i18n";
import { typeParts } from "./parameterType";
import type { Json } from "./types";

/**
 * Typed text split into list items at the commas outside double quotes, each
 * item trimmed. Quotes keep commas, and `""` inside them is a quote:
 * `"Paris, France", Lyon` holds two items. `last` is the item after the last
 * comma, which may still be being typed, and `rest` its text as typed.
 */
export function splitListText(text: string) {
  const items: string[] = [];
  let item = "";
  let quoted = false;
  let start = 0;
  for (let index = 0; index < text.length; index++) {
    const char = text[index];
    if (quoted) {
      if (char !== '"') item += char;
      else if (text[index + 1] === '"') {
        item += '"';
        index++;
      } else quoted = false;
    } else if (char === ",") {
      items.push(item.trim());
      item = "";
      start = index + 1;
    } else if (char === '"' && !item.trim()) {
      // Only a quote that opens an item quotes it: `12" screen` is one item.
      quoted = true;
      item = "";
    } else item += char;
  }
  return { items, last: item.trim(), rest: text.slice(start) };
}

/** An item as typed text, quoted when it holds a comma or a quote. */
export const quoteListItem = (text: string) =>
  /[",]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;

/** Nonempty items as list values; invalid ones stay text so validation can reject them. */
export function typedItems(type: string, items: string[]) {
  const { item: itemType } = typeParts(type);
  return items
    .map((item) => item.trim())
    .filter((item) => item !== "")
    .map((item) => {
      if (itemType === "number" && Number.isFinite(Number(item)))
        return Number(item);
      if (itemType === "boolean" && /^(true|false)$/i.test(item))
        return item.toLowerCase() === "true";
      return item;
    });
}

/** Every item of typed text, the last one included. */
export function parseListInput(type: string, text: string) {
  const { items, last } = splitListText(text);
  return typedItems(type, [...items, last]);
}

/** An item as its input shows it. */
export const listItemText = (item: Json) =>
  typeof item === "string" ? item : JSON.stringify(item);

/** Whether a list item has the type its list declares. */
export function validListItem(type: string, item: Json) {
  const { item: itemType } = typeParts(type);
  return itemType === "number"
    ? typeof item === "number" && Number.isFinite(item)
    : itemType === "boolean"
      ? typeof item === "boolean"
      : true;
}

/** Shared by the input and autosave, which must also reject invalid drafts. */
export function listInputError(
  type: string,
  value: Json | undefined,
  t: Translate,
) {
  if (!Array.isArray(value)) return "";
  const invalid = value.find((item) => !validListItem(type, item));
  return invalid === undefined
    ? ""
    : t(
        typeParts(type).item === "number"
          ? "invalidListNumber"
          : "invalidListBoolean",
      ).replace("{item}", listItemText(invalid));
}
