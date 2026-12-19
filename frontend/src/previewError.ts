import { errorDetail } from "./api";
import type { MissingInput } from "./draftPreview";
import type { Translate } from "./i18n";
import { translatedProblem } from "./problems";
import type { SqlDiagnostic } from "./types";

/** Why a draft preview failed: a refusal translated from its code, or the error it hit. */
export function previewError(error: unknown, t: Translate) {
  const detail = errorDetail(error);
  return {
    error:
      // The generic text of an active run would not say to preview again.
      detail.code === "run_active"
        ? t("previewRunActive")
        : (translatedProblem(t, detail) ??
          t("previewFailed").replace("{message}", (error as Error).message)),
    missing: detail.missing as MissingInput[] | undefined,
    diagnostic: detail.diagnostic as SqlDiagnostic | undefined,
  };
}
