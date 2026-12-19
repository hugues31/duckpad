import { ApiError, errorDetail } from "./api";
import codes from "./errorCodes.json";
import type { Translate, TranslationKey } from "./i18n";
import type { ErrorDetail } from "./types";
import { fill } from "./variables";

/** A failure as records keep it: the English text and, when it has one, its code. */
export interface Failure {
  error?: string | null;
  error_detail?: ErrorDetail | null;
}

/** The coded detail of an error, or null when it has no code. */
export function codeOf(detail: unknown): ErrorDetail | null {
  return typeof detail === "object" &&
    detail !== null &&
    typeof (detail as { code?: unknown }).code === "string"
    ? (detail as ErrorDetail)
    : null;
}

const parameter = (value: unknown) =>
  Array.isArray(value) ? value.join(", ") : String(value);

/**
 * The interface's text for a coded error, with its parameters, or null for
 * codes whose English message must stay: it carries a cause from DuckDB,
 * Python, the worker or a validation that no translation could restate.
 */
export function translatedProblem(t: Translate, detail: unknown) {
  const coded = codeOf(detail);
  if (!coded || !Object.hasOwn(codes.translated, coded.code)) return null;
  // One pass: a parameter such as a column name may itself contain `$&` or `{name}`.
  return fill(
    t(`error_${coded.code}` as TranslationKey),
    Object.fromEntries(
      Object.entries(coded).map(([name, value]) => [name, parameter(value)]),
    ),
  );
}

/** An error in the interface language: translated from its code, or its English message. */
export const problemMessage = (
  t: Translate,
  message: string,
  detail?: unknown,
) => translatedProblem(t, detail) ?? message;

/** The error of a failed record, such as a run or a node, in the interface language. */
export const failureMessage = (t: Translate, failure: Failure) =>
  problemMessage(t, failure.error || "", failure.error_detail);

/** The message of a rejected request, translated from its code when it has one. */
export const errorMessage = (t: Translate, error: unknown) =>
  problemMessage(t, (error as Error).message, errorDetail(error));

/** A rejected request, with its message in the interface language when its code has a translation. */
export function translatedError(t: Translate, error: unknown) {
  const text = error instanceof ApiError && translatedProblem(t, error.detail);
  return text
    ? new ApiError(text, (error as ApiError).status, (error as ApiError).detail)
    : error;
}
