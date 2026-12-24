import type { Diagnostic, Environment } from "./types";

/** Errors returned by the Duckpad API, or by a proxy in front of it. */
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public detail?: unknown,
  ) {
    super(message);
  }
}

/** The fields of an API error's detail, or none when it has no detail object. */
export function errorDetail(error: unknown): Record<string, unknown> {
  const detail = error instanceof ApiError ? error.detail : undefined;
  return typeof detail === "object" && detail !== null && !Array.isArray(detail)
    ? (detail as Record<string, unknown>)
    : {};
}

/** The conflict that retained a rejected save, if any. */
export const retainedConflict = (error: unknown) => {
  const detail = errorDetail(error);
  return detail.code === "edit_conflict" ? (detail.id as string) : undefined;
};

/** The environments a refused run asks to confirm, if that is why it was refused. */
export const confirmationRequired = (error: unknown) => {
  const detail = errorDetail(error);
  return detail.code === "confirmation_required"
    ? (detail.environments as Environment[])
    : undefined;
};

/** The unconnected inputs that made the server refuse a run started from the UI. */
export const refusedInputs = (error: unknown) => {
  const detail = errorDetail(error);
  return detail.code === "missing_inputs"
    ? (detail.inputs as Diagnostic[])
    : [];
};

/** Whether the API refused a request because the session ended. */
export const sessionExpired = (error: unknown) =>
  error instanceof ApiError && error.status === 401;

type Query = Record<string, string | number | boolean | undefined>;

/** Build an API path with encoded query parameters; undefined values are omitted. */
export function withQuery(path: string, query: Query) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query))
    if (value !== undefined) params.set(key, String(value));
  return `${path}?${params}`;
}

/** Absolute URL of an API path, for links and frames the browser loads itself. */
export const apiUrl = (path: string) => "/api" + path;

const expiryListeners = new Set<() => void>();
// Counts sign-ins: a request sent before the latest one carried the ended session.
let sessions = 0;

/** Record that the user signed in, so refusals of earlier requests no longer end the session. */
export function signedIn() {
  sessions++;
}

/** Call `listener` whenever the API rejects the session; returns an unsubscribe function. */
export function onSessionExpired(listener: () => void) {
  expiryListeners.add(listener);
  return () => {
    expiryListeners.delete(listener);
  };
}

async function readError(response: Response, session = sessions) {
  // Every request reports an expired session here, so callers never check for 401 themselves.
  if (response.status === 401 && session === sessions)
    for (const listener of expiryListeners) listener();
  const json = response.headers
    .get("content-type")
    ?.includes("application/json");
  const body = json ? await response.json().catch(() => null) : null;
  return new ApiError(
    body?.error || response.statusText || "Request failed",
    response.status,
    body?.detail,
  );
}

const request = (path: string, options?: RequestInit) =>
  fetch(apiUrl(path), {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", ...options?.headers },
  });

/** Call the API; `T` describes the JSON response, which is not checked. */
export async function api<T = unknown>(
  path: string,
  options?: RequestInit,
  onResponse?: (response: Response) => void,
): Promise<T> {
  const session = sessions;
  const response = await request(path, options);
  if (!response.ok) throw await readError(response, session);
  onResponse?.(response);
  return response.json();
}

/**
 * Read a polled resource unless it still matches the entity tag of the copy held:
 * null when unchanged (304), otherwise the value with its new tag. API responses are
 * never stored by the browser, so the caller keeps the copy and its tag.
 */
export async function apiUnlessUnchanged<T = unknown>(
  path: string,
  tag: string | null,
  options?: RequestInit,
): Promise<{ value: T; tag: string | null } | null> {
  const session = sessions;
  const response = await request(
    path,
    tag
      ? { ...options, headers: { ...options?.headers, "If-None-Match": tag } }
      : options,
  );
  if (tag && response.status === 304) return null;
  if (!response.ok) throw await readError(response, session);
  return {
    value: (await response.json()) as T,
    tag: response.headers.get("ETag"),
  };
}

export const send = (data: unknown, method = "POST"): RequestInit => ({
  method,
  body: JSON.stringify(data),
});

/** Download the saved declarative files of the current working branch. */
export async function downloadProject(worktree: string) {
  const response = await fetch(
    apiUrl(`/worktrees/${encodeURIComponent(worktree)}/archive.zip`),
    { credentials: "same-origin" },
  );
  if (!response.ok) throw await readError(response);
  saveBlob(await response.blob(), "duckpad-project.zip");
}

/** Save a file held in memory through the browser's download. */
export function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  // Leave the object URL alive long enough for the browser to start reading it.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** What a project archive cannot carry, reported after an import. */
export interface ImportWarnings {
  extensions?: string[];
  connections: string[];
  files: string[];
}

/** Recreate a project from a downloaded ZIP; an empty name keeps the archive's. */
export async function importProjectArchive(
  file: File,
  name: string,
): Promise<{ id: string; project: string; warnings: ImportWarnings }> {
  const form = new FormData();
  form.append("file", file);
  form.append("name", name);
  const response = await fetch(apiUrl("/projects/import"), {
    method: "POST",
    body: form,
    credentials: "same-origin",
  });
  if (!response.ok) throw await readError(response);
  return response.json();
}

/** Store a file in the project and return its relative resource name. */
export async function uploadFile(file: File, worktree: string) {
  return (await uploadSourceFile(file, worktree)).path;
}

export async function uploadSourceFile(file: File, worktree: string) {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(
    apiUrl(`/worktrees/${encodeURIComponent(worktree)}/uploads`),
    {
      method: "POST",
      body: form,
      credentials: "same-origin",
    },
  );
  if (!response.ok) throw await readError(response);
  return response.json() as Promise<{
    path: string;
    name: string;
    template: string;
    code: string;
  }>;
}

/** Import a server-platform extension without the backend downloading anything. */
export async function importExtension(file: File, source: string) {
  const form = new FormData();
  form.append("file", file);
  form.append("source", source);
  const response = await fetch(apiUrl("/extensions/import"), {
    method: "POST",
    body: form,
    credentials: "same-origin",
  });
  if (!response.ok) throw await readError(response);
  return response.json();
}

/** Stream the events of a response, through the same session/error boundary as every other API call. */
export async function streamEvents<Event>(
  path: string,
  body: unknown,
  onEvent: (event: Event) => void,
  signal: AbortSignal,
) {
  const response = await fetch(apiUrl(path), {
    credentials: "same-origin",
    ...send(body),
    headers: { "Content-Type": "application/json" },
    signal,
  });
  if (!response.ok) throw await readError(response);
  if (!response.body)
    throw new ApiError("The assistant stream is unavailable", 502);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) if (line.trim()) onEvent(JSON.parse(line));
      if (done) break;
    }
    if (buffer.trim()) onEvent(JSON.parse(buffer));
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

export const streamAssistant = streamEvents<
  import("./assistantTypes").AssistantEvent
>;
