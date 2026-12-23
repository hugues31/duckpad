import { Library, Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, send } from "./api";
import { useT } from "./i18n";
import { ConfirmModal, ModalForm } from "./modals";
import { toast } from "./toasts";
import type { Environment } from "./types";
import { fill } from "./variables";

export default function EnvironmentsPanel({
  environments,
  refresh,
}: {
  environments: Environment[];
  refresh: () => Promise<void>;
}) {
  const t = useT();
  const [editing, setEditing] = useState<Environment | null>(null);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<Environment | null>(null);
  function edit(environment: Environment, create = false) {
    setCreating(create);
    setEditing(environment);
  }
  return (
    <section>
      <div className="page-heading">
        <div>
          <h2>{t("environments")}</h2>
          <p className="muted">{t("instanceEnvironmentsHint")}</p>
        </div>
        <button
          className="button primary"
          onClick={() =>
            edit(
              {
                id: "",
                label: "",
                color: "#31a878",
                confirm_before_run: false,
                feeds_catalog: false,
              },
              true,
            )
          }
        >
          <Plus size={16} />
          {t("addEnvironment")}
        </button>
      </div>
      <div className="environment-list">
        {environments.map((environment) => (
          <article
            className="environment-card"
            key={environment.id}
            aria-label={environment.label}
          >
            <span
              className="env-dot"
              style={{ background: environment.color }}
            />
            <div className="grow">
              <strong>{environment.label}</strong>
              <code>{environment.id}</code>
              <div className="environment-policies">
                <span className="environment-policy">
                  {environment.confirm_before_run && <ShieldCheck size={14} />}
                  {t(
                    environment.confirm_before_run
                      ? "confirmEveryRun"
                      : "runWithoutConfirmation",
                  )}
                </span>
                {environment.feeds_catalog && (
                  <span className="environment-policy catalog">
                    <Library size={14} aria-hidden="true" />
                    {t("feedsTheCatalog")}
                  </span>
                )}
              </div>
            </div>
            <button
              className="button secondary small"
              aria-label={`${t("edit")} · ${environment.label}`}
              onClick={() => edit(environment)}
            >
              <Pencil size={14} />
              {t("edit")}
            </button>
            <button
              className="icon danger"
              aria-label={`${t("delete")} · ${environment.label}`}
              title={
                environments.length === 1
                  ? t("keepOneEnvironment")
                  : t("deleteEnvironment")
              }
              disabled={environments.length === 1}
              onClick={() => setDeleting(environment)}
            >
              <Trash2 size={16} />
            </button>
          </article>
        ))}
      </div>
      {editing && (
        <ModalForm
          title={t(creating ? "addEnvironment" : "editEnvironment")}
          onClose={() => setEditing(null)}
          submitLabel={t("save")}
          onSubmit={async () => {
            await api(
              creating
                ? "/environments"
                : `/environments/${encodeURIComponent(editing.id)}`,
              send(
                { ...editing, feeds_catalog: Boolean(editing.feeds_catalog) },
                creating ? "POST" : "PUT",
              ),
            );
            await refresh();
          }}
        >
          {({ pending }) => (
            <>
              <label className="field">
                <span>{t("identifier")}</span>
                <input
                  aria-label={t("identifier")}
                  aria-describedby="environment-identifier-hint"
                  required
                  pattern="[a-zA-Z][a-zA-Z0-9_-]*"
                  maxLength={64}
                  disabled={!creating || pending}
                  value={editing.id}
                  onChange={(event) =>
                    setEditing({ ...editing, id: event.target.value })
                  }
                />
                <small className="muted" id="environment-identifier-hint">
                  {t("environmentIdentifierHint")}
                </small>
              </label>
              <label className="field">
                <span>{t("environmentLabel")}</span>
                <input
                  required
                  maxLength={80}
                  disabled={pending}
                  value={editing.label}
                  onChange={(event) =>
                    setEditing({ ...editing, label: event.target.value })
                  }
                />
              </label>
              <label className="field">
                <span>{t("environmentColor")}</span>
                <input
                  className="environment-color"
                  type="color"
                  disabled={pending}
                  value={editing.color}
                  onChange={(event) =>
                    setEditing({ ...editing, color: event.target.value })
                  }
                />
              </label>
              <label className="environment-toggle">
                <input
                  type="checkbox"
                  disabled={pending}
                  checked={editing.confirm_before_run}
                  onChange={(event) =>
                    setEditing({
                      ...editing,
                      confirm_before_run: event.target.checked,
                    })
                  }
                />
                {t("confirmEveryRun")}
              </label>
              <p className="muted small">{t("environmentConfirmationHint")}</p>
              <label className="environment-toggle">
                <input
                  type="checkbox"
                  disabled={pending}
                  checked={Boolean(editing.feeds_catalog)}
                  onChange={(event) =>
                    setEditing({
                      ...editing,
                      feeds_catalog: event.target.checked,
                    })
                  }
                />
                {t("feedsTheCatalog")}
              </label>
              {(() => {
                const currentCatalogEnv = environments.find(
                  (item) => item.feeds_catalog && item.id !== editing.id,
                );
                if (editing.feeds_catalog && currentCatalogEnv) {
                  return (
                    <p className="notice warning small">
                      {fill(t("feedsCatalogReplaceHint"), {
                        name: currentCatalogEnv.label,
                      })}
                    </p>
                  );
                }
                return <p className="muted small">{t("feedsCatalogHint")}</p>;
              })()}
              {creating && (
                <p className="muted small">{t("environmentConnectionHint")}</p>
              )}
            </>
          )}
        </ModalForm>
      )}
      {deleting && (
        <ConfirmModal
          title={t("deleteEnvironment")}
          confirmLabel={t("delete")}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await api(`/environments/${encodeURIComponent(deleting.id)}`, {
              method: "DELETE",
            });
            toast.success(
              t("environmentDeleted").replace("{name}", deleting.label),
            );
            await refresh();
          }}
        >
          <p>
            <strong>{deleting.label}</strong> ({deleting.id})
          </p>
          <p>{t("deleteEnvironmentHint")}</p>
          {deleting.feeds_catalog && (
            <p className="notice warning" role="alert">
              {t("deleteCatalogEnvironmentWarning")}
            </p>
          )}
        </ConfirmModal>
      )}
    </section>
  );
}
