import type { Json } from "./types";

/**
 * The fields of a stored entry that this release does not know. Saves keep
 * them as written, like the server, which reports them as warnings.
 */
export function unknownFields(
  entry: unknown,
  known: readonly string[],
): Record<string, Json> {
  if (!entry || typeof entry !== "object" || Array.isArray(entry)) return {};
  return Object.fromEntries(
    Object.entries(entry).filter(([key]) => !known.includes(key)),
  ) as Record<string, Json>;
}
