import { KeyRound, PlugZap, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, send } from "./api";
import { translatedError } from "./problems";
import { FAMILIES, familyOf } from "./connectionFamilies";
import { countLabel, useT } from "./i18n";
import { ConfirmModal, ModalForm } from "./modals";
import ParameterInput from "./ParameterInput";
import SecretInput from "./SecretInput";
import Select, { StoredValueOptions } from "./Select";
import { toast } from "./toasts";
import type { Connection, ConnectionTest, Json, Workspace } from "./types";

export default function ConnectionEditorModal({
  connection,
  chosenEnvironment,
  setEnv,
  creating,
  workspace,
  refresh,
  onCreated,
  onClose,
}: {
  connection: Connection;
  chosenEnvironment: string;
  setEnv: (environment: string) => void;
  creating: boolean;
  workspace: Workspace;
  refresh: () => Promise<void>;
  onCreated?: (connection: Connection) => Promise<void>;
  onClose: () => void;
}) {
  const t = useT();
  const [selected, setSelectedState] = useState<Connection>(connection);
  // A retry after a failed `onCreated` updates the connection created by the first attempt.
  const [created, setCreated] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const isNew = creating && !created;
  const sharedCount =
    workspace.catalog.shared_description_counts?.[selected.id] ?? 0;
  const selectedRef = useRef<Connection>(connection);
  const setSelected = (value: Connection) => {
    selectedRef.current = value;
    setSelectedState(value);
  };
  const { catalog } = workspace;
  // Environments can be deleted in the settings; fall back to the first one.
  const env = catalog.environments.includes(chosenEnvironment)
    ? chosenEnvironment
    : catalog.environments[0];
  // The test of the form's values in one environment. Editing them, or switching environment
  // or connection, drops it, and the answer of a test still running is then ignored.
  const [test, setTest] = useState<{
    environment: string;
    result?: ConnectionTest;
    error?: string;
  } | null>(null);
  const testAttempt = useRef(0);
  const connectorOf = (id?: string) =>
    catalog.connectors.find((c) => c.id === id);
  const definition = connectorOf(selected?.connector);
  const label = (id: string) =>
    catalog.environment_details.find((e) => e.id === id)?.label ?? id;
  const resetTest = () => {
    testAttempt.current += 1;
    setTest(null);
  };
  const testConnection = () => {
    resetTest();
    const attempt = testAttempt.current;
    const environment = env;
    const settle = (outcome: { result?: ConnectionTest; error?: string }) => {
      if (testAttempt.current === attempt) setTest({ environment, ...outcome });
    };
    setTest({ environment });
    api<ConnectionTest>(
      "/catalog/connection/test",
      send({ connection: selectedRef.current, environment }),
    ).then(
      (result) => settle({ result }),
      (e: unknown) => settle({ error: (e as Error).message }),
    );
  };
  const testing = test !== null && !test.result && test.error === undefined;
  // The test button sits in the footer: bring its answer, at the end of the form, into view.
  const outcome = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (test && !testing) outcome.current?.scrollIntoView({ block: "nearest" });
  }, [test, testing]);
  const changeValue = (name: string, value: Json | undefined) => {
    resetTest();
    const old = selectedRef.current!;
    const values = { ...old.environments?.[env] };
    if (value === undefined) delete values[name];
    else values[name] = value;
    setSelected({
      ...old,
      environments: {
        ...old.environments,
        [env]: values,
      },
    });
  };
  return (
    <>
      <ModalForm
        title={selected.name || t("newConnection")}
        onClose={onClose}
        submitLabel={t("save")}
        onSubmit={async (form) => {
          // Enter can submit a form while a parameter still has focus.
          const active = document.activeElement;
          if (active instanceof HTMLElement && form.contains(active))
            active.blur();
          if (!form.reportValidity()) return false;

          const data = structuredClone(selectedRef.current!);
          for (const environment of Object.keys(data.environments)) {
            for (const parameter of definition?.parameters || []) {
              if (
                parameter.type !== "number" &&
                data.environments[environment][parameter.name] === undefined &&
                parameter.default !== undefined
              )
                data.environments[environment][parameter.name] =
                  parameter.default;
            }
          }
          try {
            await api(`/catalog/connection?create=${isNew}`, send(data, "PUT"));
          } catch (error) {
            throw translatedError(t, error);
          }
          if (isNew) setCreated(true);
          await refresh();
          if (creating) await onCreated?.(data);
        }}
        actions={({ pending: saving }) => (
          <>
            <button
              type="button"
              className="button secondary small"
              disabled={saving || testing}
              onClick={testConnection}
            >
              <PlugZap size={14} />
              {t(testing ? "testingConnection" : "testConnection")}
            </button>
            {!isNew && (
              <button
                type="button"
                className="button secondary danger small"
                disabled={saving || testing}
                onClick={() => setDeleting(true)}
              >
                <Trash2 size={14} />
                {t("delete")}
              </button>
            )}
            <span className="spacer" />
          </>
        )}
      >
        {({ pending: saving }) => (
          <>
            <label className="field">
              <span>{t("identifier")}</span>
              <input
                aria-label={t("identifier")}
                aria-describedby="connection-identifier-hint"
                required
                pattern="[a-zA-Z][a-zA-Z0-9_-]*"
                disabled={!isNew || saving}
                value={selected.id}
                onChange={(e) =>
                  setSelected({ ...selected, id: e.target.value })
                }
              />
              <small className="muted" id="connection-identifier-hint">
                {t("connectionIdentifierHint")}
              </small>
            </label>
            <label className="field">
              <span>{t("name")}</span>
              <input
                required
                disabled={saving}
                value={selected.name}
                onChange={(e) =>
                  setSelected({ ...selected, name: e.target.value })
                }
              />
            </label>
            <label className="field">
              <span>{t("connector")}</span>
              <Select
                disabled={saving}
                value={selected.connector}
                onChange={(e) => {
                  resetTest();
                  const connector = e.target.value;
                  const parameters = new Set(
                    catalog.connectors
                      .find((c) => c.id === connector)
                      ?.parameters?.map((p) => p.name),
                  );
                  setSelected({
                    ...selected,
                    connector,
                    environments: Object.fromEntries(
                      Object.entries(selected.environments).map(
                        ([environment, values]) => [
                          environment,
                          Object.fromEntries(
                            Object.entries(values).filter(([name]) =>
                              parameters.has(name),
                            ),
                          ),
                        ],
                      ),
                    ),
                  });
                }}
              >
                {FAMILIES.map(({ family, label }) => (
                  <optgroup key={family} label={t(label)}>
                    {catalog.connectors
                      .filter((c) => familyOf(c) === family)
                      .map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}
                        </option>
                      ))}
                  </optgroup>
                ))}
              </Select>
            </label>
            <label className="field">
              <span>{t("connectionDescriptionEditors")}</span>
              <Select
                aria-label={t("connectionDescriptionEditors")}
                disabled={saving}
                value={selected.description_editors ?? "editors"}
                onChange={(e) =>
                  setSelected({
                    ...selected,
                    description_editors: e.target.value as "editors" | "admins",
                  })
                }
              >
                <option value="editors">
                  {t("connectionDescriptionEditorsProject")}
                </option>
                <option value="admins">
                  {t("connectionDescriptionEditorsAdmins")}
                </option>
              </Select>
              <small className="muted">
                {t("connectionDescriptionEditorsHint")}
              </small>
            </label>
            <div className="tabs">
              {catalog.environment_details.map((e) => (
                <button
                  type="button"
                  key={e.id}
                  className={e.id === env ? "active" : ""}
                  aria-pressed={e.id === env}
                  onClick={() => {
                    setEnv(e.id);
                    resetTest();
                  }}
                >
                  <span className="env-dot" style={{ background: e.color }} />
                  {e.label}
                </button>
              ))}
            </div>
            {definition?.parameters?.map((p) => {
              const name = p.label || p.name;
              // The description stays out of the accessible name.
              const hint = p.description
                ? `connection-parameter-${p.name}-hint`
                : undefined;
              // A secret has two controls, a source and a value, each with its own label.
              const Field =
                p.secret && !["boolean", "number", "choice"].includes(p.type!)
                  ? "div"
                  : "label";
              // Saving stores the default of a parameter left unset, as a select shows it.
              const stored =
                selected.environments?.[env]?.[p.name] ?? p.default;
              const options =
                p.type === "boolean" ? ["true", "false"] : p.choices || [];
              return (
                <Field
                  className="field"
                  key={`${selected.connector}:${env}:${p.name}`}
                >
                  <span>
                    {p.secret && <KeyRound size={12} />} {name}
                  </span>
                  {p.type === "boolean" || p.type === "choice" ? (
                    <Select
                      aria-label={name}
                      aria-describedby={hint}
                      disabled={saving}
                      value={stored === undefined ? "" : String(stored)}
                      onChange={(e) =>
                        changeValue(
                          p.name,
                          p.type === "boolean"
                            ? e.target.value === "true"
                            : e.target.value,
                        )
                      }
                    >
                      <StoredValueOptions
                        value={
                          stored === undefined ? undefined : String(stored)
                        }
                        options={options}
                      />
                      {options.map((option) => (
                        <option key={option} value={option}>
                          {option}
                        </option>
                      ))}
                    </Select>
                  ) : p.type === "number" ? (
                    <ParameterInput
                      label={name}
                      disabled={saving}
                      secret={p.secret}
                      value={
                        selected.environments?.[env]?.[p.name] ?? p.default
                      }
                      onChange={(value) => changeValue(p.name, value)}
                    />
                  ) : p.secret ? (
                    <SecretInput
                      label={name}
                      hint={hint}
                      disabled={saving}
                      value={
                        selected.environments?.[env]?.[p.name] ?? p.default
                      }
                      saved={
                        creating
                          ? undefined
                          : catalog.connections.find(
                              (c) => c.id === selected.id,
                            )?.environments?.[env]?.[p.name]
                      }
                      onChange={(value) => changeValue(p.name, value)}
                    />
                  ) : (
                    <input
                      aria-label={name}
                      aria-describedby={hint}
                      disabled={saving}
                      value={String(
                        selected.environments?.[env]?.[p.name] ??
                          p.default ??
                          "",
                      )}
                      onChange={(e) => changeValue(p.name, e.target.value)}
                    />
                  )}
                  {hint && (
                    <small className="muted" id={hint}>
                      {p.description}
                    </small>
                  )}
                </Field>
              );
            })}
            <p className="muted small">{t("secretHint")}</p>
            <p className="muted small">{t("connectionTestHint")}</p>

            {test?.result && (
              <div ref={outcome} className="notice success" role="status">
                {test.result.schemas
                  ? t("connectionTestPassed")
                      .replace("{environment}", label(test.environment))
                      .replace("{schemas}", String(test.result.schemas.length))
                      .replace(
                        "{tables}",
                        String(test.result.tables?.length ?? 0),
                      )
                  : t("connectionTestReady").replace(
                      "{environment}",
                      label(test.environment),
                    )}
              </div>
            )}
            {test?.error && (
              <div
                ref={outcome}
                className="notice error connection-test-error"
                role="alert"
              >
                {test.error}
              </div>
            )}
          </>
        )}
      </ModalForm>
      {deleting && (
        <ConfirmModal
          title={t("deleteConnection")}
          confirmLabel={t("delete")}
          onClose={() => setDeleting(false)}
          onConfirm={async () => {
            try {
              await api(
                `/catalog/connection/${encodeURIComponent(selected.id)}`,
                { method: "DELETE" },
              );
            } catch (error) {
              throw translatedError(t, error);
            }
            toast.success(
              t("connectionDeleted").replace("{name}", selected.name),
            );
            await refresh();
            setDeleting(false);
            onClose();
          }}
        >
          <p>
            <strong>{selected.name}</strong> ({selected.id})
          </p>
          <p>
            {sharedCount > 0
              ? countLabel(
                  t,
                  sharedCount,
                  "deleteConnectionSharedOne",
                  "deleteConnectionShared",
                )
              : t("deleteConnectionSharedAny")}
          </p>
          <p className="muted small">{t("deleteConnectionHint")}</p>
        </ConfirmModal>
      )}
    </>
  );
}
