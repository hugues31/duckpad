import { useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router";
import { api, errorDetail, send } from "./api";
import { useT } from "./i18n";
import { ConfirmModal } from "./modals";

/**
 * Fetch, pull and push use the account's SSH key, which needs consent for the
 * origin it connects to: a refused action asks for it, then runs again.
 */
export function useGitNetwork(
  base: string,
  run: (action: () => Promise<unknown>) => Promise<unknown>,
) {
  const t = useT();
  const [keyRequired, setKeyRequired] = useState(false);
  const [consent, setConsent] = useState<{
    url: string;
    retry: () => Promise<void>;
  } | null>(null);
  const network = (action: () => Promise<void>): Promise<unknown> => {
    setKeyRequired(false);
    return run(async () => {
      try {
        await action();
      } catch (e) {
        const detail = errorDetail(e);
        if (detail.code === "ssh_consent_required") {
          setConsent({ url: detail.url as string, retry: action });
          return;
        }
        if (detail.code === "ssh_key_required") setKeyRequired(true);
        throw e;
      }
    });
  };
  /** The link to the account's SSH key, after a refusal for lack of one. */
  const keyLink = (onNavigate?: () => void) =>
    keyRequired ? (
      <Link
        className="button secondary small"
        to="/user-settings/ssh-key"
        onClick={onNavigate}
      >
        {t("openUserSettings")}
      </Link>
    ) : undefined;
  const dialog =
    consent &&
    createPortal(
      <ConfirmModal
        title={t("confirmGitOrigin")}
        confirmLabel={t("useSshKeyForOrigin")}
        onConfirm={async () => {
          await api(`${base}/consent`, send({ url: consent.url }));
          void network(consent.retry);
        }}
        onClose={() => setConsent(null)}
      >
        <p>{t("gitConsentDescription")}</p>
        <code className="git-consent-url">{consent.url}</code>
        <p className="muted">{t("gitConsentRenewal")}</p>
      </ConfirmModal>,
      document.body,
    );
  return { network, keyLink, dialog };
}
