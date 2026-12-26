import { errorDetail } from "./api";
import type { CatalogResourceKind } from "./dataCatalogTypes";

/** One unsaved description draft held in memory for a Catalog resource or column. */
export interface CatalogDraft {
  /** Text currently typed by the user. */
  text: string;
  /** Displayed description when the draft was started. */
  baseText: string;
  /** Stored shared description when the draft was started (checked on save). */
  baseShared: string;
}

/** What the server reported when a save detected a concurrent edit. */
export interface CatalogDraftConflict {
  current: string;
  author: string;
  updatedAt: string;
}

/** Resolved conflict details shown inside an editor or closed draft row. */
export interface ResolvedDraftConflict {
  currentText: string;
  currentShared: string;
  author: string;
}

export type CatalogResourceDrafts = Record<string, CatalogDraft>;
export type CatalogDraftStore = Record<string, CatalogResourceDrafts>;

export const RESOURCE_DRAFT_KEY = "resource";

/** Stable key identifying a connection-backed table, view or storage file. */
export function catalogResourceKey(
  connection: string,
  resource: { kind: CatalogResourceKind; schema?: string; name: string },
): string {
  return `${connection}\0${resource.kind}\0${resource.schema || ""}\0${resource.name}`;
}

/** Stable key identifying a column field within a resource's draft map. */
export function columnDraftKey(column: string): string {
  return `column\0${column}`;
}

/** Whether the description on the server changed after this draft started. */
export function hasExternalChange(
  draft: CatalogDraft | undefined,
  currentText: string,
  currentShared: string,
): boolean {
  if (!draft) return false;
  return currentText !== draft.baseText || currentShared !== draft.baseShared;
}

/** Combine loaded detail data and any 409 save response into an active conflict. */
export function resolveDraftConflict(
  draft: CatalogDraft | undefined,
  currentText: string,
  currentShared: string,
  currentAuthor: string | null,
  databaseComment: string,
  serverConflict: CatalogDraftConflict | null,
): ResolvedDraftConflict | null {
  if (serverConflict && serverConflict.current !== currentShared) {
    return {
      currentText: serverConflict.current || databaseComment,
      currentShared: serverConflict.current,
      author: serverConflict.author,
    };
  }
  if (hasExternalChange(draft, currentText, currentShared)) {
    return {
      currentText,
      currentShared,
      author: currentAuthor ?? "",
    };
  }
  return null;
}

/** Update or clear one draft entry; returns the same store reference when unchanged. */
export function setCatalogDraft(
  store: CatalogDraftStore,
  resourceKey: string,
  fieldKey: string,
  text: string,
  currentText: string,
  currentShared: string,
  keepUnchanged = false,
): CatalogDraftStore {
  const resourceDrafts = store[resourceKey];
  const existing = resourceDrafts?.[fieldKey];
  const baseText = existing ? existing.baseText : currentText;
  const baseShared = existing ? existing.baseShared : currentShared;

  // Reverting back to the untouched server value removes the draft cleanly.
  if (
    !keepUnchanged &&
    text === baseText &&
    text === currentText &&
    baseShared === currentShared
  ) {
    if (!existing) return store;
    return clearCatalogDraft(store, resourceKey, fieldKey);
  }
  if (existing && existing.text === text) return store;
  return {
    ...store,
    [resourceKey]: {
      ...resourceDrafts,
      [fieldKey]: { text, baseText, baseShared },
    },
  };
}

/** Remove one draft entry; returns the same store reference when already absent. */
export function clearCatalogDraft(
  store: CatalogDraftStore,
  resourceKey: string,
  fieldKey: string,
): CatalogDraftStore {
  const resourceDrafts = store[resourceKey];
  if (!resourceDrafts || !Object.hasOwn(resourceDrafts, fieldKey)) {
    return store;
  }
  const rest = { ...resourceDrafts };
  delete rest[fieldKey];
  const next = { ...store };
  if (Object.keys(rest).length === 0) {
    delete next[resourceKey];
  } else {
    next[resourceKey] = rest;
  }
  return next;
}

/** Extract concurrent-edit details when the API rejects a stale description save. */
export function descriptionChangedConflict(
  error: unknown,
): CatalogDraftConflict | null {
  const detail = errorDetail(error);
  if (detail.code !== "description_changed") return null;
  return {
    current: typeof detail.current === "string" ? detail.current : "",
    author: typeof detail.author === "string" ? detail.author : "",
    updatedAt: typeof detail.updated_at === "string" ? detail.updated_at : "",
  };
}
