import { CircleAlert, CircleCheck, Loader2, Plus, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useLanguage, useT } from "./i18n";
import ListInput from "./ListInput";
import { ModalForm } from "./modals";
import { translatedError } from "./problems";
import type {
  PublishedDataset,
  PublishedDatasetSummary,
  PublishedOutput,
} from "./publishedDatasets";
import { useDayTime } from "./relativeTime";
import {
  formatMeasure,
  MAX_FORMULA_LENGTH,
  MAX_NAME_LENGTH,
  MAX_TEXT_LENGTH,
  nameProblem,
  relationshipName,
  type Measure,
  type MeasureCheck,
  type Relationship,
  type RelationshipCheck,
} from "./semantics";
import { acceptedMatch, checkMeasure } from "./semanticsChecks";
import type { Column } from "./types";
import { useApiResource, useResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { fill } from "./variables";

/** Add or change a measure: its formula is checked while it is typed. */
export function MeasureDialog({
  worktree,
  output,
  columns,
  measure,
  others,
  onSave,
  onClose,
}: {
  worktree: string;
  output: PublishedOutput;
  columns: Column[];
  measure?: Measure;
  others: Measure[];
  onSave: (measure: Measure) => Promise<unknown>;
  onClose: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [name, setName] = useState(measure?.name ?? "");
  const [formula, setFormula] = useState(measure?.formula ?? "");
  const [description, setDescription] = useState(measure?.description ?? "");
  const [format, setFormat] = useState(measure?.format ?? "number");
  const [synonyms, setSynonyms] = useState(measure?.synonyms ?? []);
  const invalid = name ? nameProblem(name, others) : null;
  const currencies = useMemo(() => {
    const names = new Intl.DisplayNames(language, { type: "currency" });
    const codes = Intl.supportedValuesOf("currency");
    // A code this browser does not know is still the one of the file.
    if (/^[A-Z]{3}$/.test(format) && !codes.includes(format))
      codes.push(format);
    return codes.map((code) => ({ code, name: names.of(code) ?? code }));
  }, [language, format]);
  return (
    <ModalForm
      title={t(measure ? "semanticsEditMeasure" : "semanticsAddMeasure")}
      className="semantics-form"
      submitLabel={t(measure ? "save" : "add")}
      disabled={!name || !!invalid || !formula.trim()}
      onSubmit={async () => {
        try {
          await checkMeasure(worktree, output, formula.trim());
          await onSave({ name, formula, description, format, synonyms });
        } catch (error) {
          throw translatedError(t, error);
        }
      }}
      onClose={onClose}
    >
      <label className="field">
        <span>{t("name")}</span>
        <input
          required
          data-autofocus
          className="semantics-code"
          maxLength={MAX_NAME_LENGTH}
          value={name}
          placeholder="margin_rate"
          aria-invalid={!!invalid}
          aria-describedby="semantics-name-hint"
          onChange={(event) =>
            // A name is one word: what separates words becomes an underscore.
            setName(event.target.value.replace(/[\s-]+/g, "_"))
          }
        />
        <small
          id="semantics-name-hint"
          className={invalid ? "danger" : "muted"}
          role={invalid ? "alert" : undefined}
        >
          {t(invalid ?? "semanticsNameHint")}
        </small>
      </label>
      <label className="field">
        <span>{t("semanticsFormula")}</span>
        <textarea
          required
          rows={2}
          spellCheck={false}
          className="semantics-code"
          maxLength={MAX_FORMULA_LENGTH}
          value={formula}
          placeholder={exampleFormula(columns)}
          aria-describedby="semantics-formula-check"
          onChange={(event) => setFormula(event.target.value)}
        />
      </label>
      <FormulaCheck
        key={formula.trim()}
        worktree={worktree}
        output={output}
        formula={formula.trim()}
        format={format}
      />
      <label className="field">
        <span>{t("semanticsMeaning")}</span>
        <textarea
          rows={2}
          maxLength={MAX_TEXT_LENGTH}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </label>
      <div className="publication-fields">
        <label className="field">
          <span>{t("semanticsFormat")}</span>
          <select
            value={format}
            onChange={(event) => setFormat(event.target.value)}
          >
            <option value="number">{t("formatNumber")}</option>
            <option value="percent">{t("formatPercent")}</option>
            <optgroup label={t("formatCurrency")}>
              {currencies.map(({ code, name }) => (
                <option key={code} value={code}>
                  {code} · {name}
                </option>
              ))}
            </optgroup>
          </select>
        </label>
        <div className="field">
          <span>{t("semanticsSynonyms")}</span>
          <ListInput
            type="list<text>"
            label={t("semanticsSynonyms")}
            placeholder={t("semanticsSynonymsExample")}
            value={synonyms}
            onChange={(value) => setSynonyms(value.map(String))}
          />
        </div>
      </div>
    </ModalForm>
  );
}

/** An aggregate on a column of the dataset, to show how a formula reads. */
function exampleFormula(columns: Column[]) {
  const number = columns.find(({ type }) =>
    /^(DECIMAL|DOUBLE|FLOAT|U?(BIG|HUGE)INT)/i.test(type),
  );
  return number ? `SUM(${number.name})` : "COUNT(*)";
}

/** What a formula reads or why it is refused, and its value when someone asks for it. */
function FormulaCheck({
  worktree,
  output,
  formula,
  format,
}: {
  worktree: string;
  output: PublishedOutput;
  formula: string;
  format: string;
}) {
  const t = useT();
  const language = useLanguage();
  const dayTime = useDayTime();
  // The check waits for a pause in the typing: another formula remounts this component.
  const [settled, setSettled] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(true), 350);
    return () => clearTimeout(timer);
  }, []);
  const check = useResource<MeasureCheck>(
    settled && formula ? formula : null,
    (signal) => checkMeasure(worktree, output, formula, false, signal),
  );
  const computing = useAsyncAction();
  const [value, setValue] = useState<MeasureCheck | null>(null);
  const { data, error } = check;
  return (
    <div className="semantics-check" id="semantics-formula-check" role="status">
      {error ? (
        <p className="danger">
          <CircleAlert size={13} aria-hidden="true" />
          {error}
        </p>
      ) : data ? (
        <>
          <p>
            <CircleCheck size={13} aria-hidden="true" />
            <span>
              {data.columns.length
                ? fill(t("semanticsReads"), {
                    columns: data.columns.join(", "),
                  })
                : t("semanticsReadsRows")}
            </span>
          </p>
          {data.new.length > 0 && (
            <p className="muted">
              {fill(t("semanticsColumnsNew"), {
                columns: data.new.join(", "),
              })}
            </p>
          )}
          <p>
            {value ? (
              <span className="semantics-value">
                <strong>
                  {formatMeasure(value.value ?? null, format, language)}
                </strong>{" "}
                <span className="muted">
                  {fill(t("semanticsValueOn"), {
                    rows: (value.rows ?? 0).toLocaleString(),
                    when: dayTime(value.updated ?? ""),
                  })}
                </span>
              </span>
            ) : (
              <button
                type="button"
                className="text-button"
                disabled={computing.pending}
                onClick={() =>
                  void computing.run(async () =>
                    setValue(
                      await checkMeasure(worktree, output, formula, true),
                    ),
                  )
                }
              >
                {computing.pending && (
                  <Loader2 size={12} className="spin" aria-hidden="true" />
                )}
                {t("semanticsCompute")}
              </button>
            )}
          </p>
          {computing.error && <p className="danger">{computing.error}</p>}
        </>
      ) : (
        <p className="muted">
          {t(formula ? "semanticsChecking" : "semanticsFormulaHint")}
        </p>
      )}
    </div>
  );
}

type Pair = [own: string, other: string];

/** Add or change a relationship: one that would repeat rows is refused when saving. */
export function RelationshipDialog({
  worktree,
  output,
  columns,
  datasets,
  relationship,
  others,
  onMatch,
  onSave,
  onClose,
}: {
  worktree: string;
  output: PublishedOutput;
  columns: Column[];
  /** The datasets this account can read, besides the one it starts from. */
  datasets: PublishedDatasetSummary[];
  relationship?: Relationship;
  others: Relationship[];
  onMatch: (relationship: Relationship, match: RelationshipCheck) => void;
  onSave: (relationship: Relationship) => Promise<unknown>;
  onClose: () => void;
}) {
  const t = useT();
  const [dataset, setDataset] = useState(relationship?.dataset ?? "");
  const [written, setWritten] = useState<Pair[] | null>(() =>
    relationship ? Object.entries(relationship.columns) : null,
  );
  const target = useApiResource<PublishedDataset>(
    dataset ? `/published-datasets/${encodeURIComponent(dataset)}` : null,
  );
  const known = target.data?.columns ?? [];
  const pairs = written ?? likelyPairs(columns, target.data);
  const matched = Object.fromEntries(
    pairs.filter(([own, other]) => own && other),
  );
  const complete =
    pairs.length > 0 && Object.keys(matched).length === pairs.length;
  const listed =
    dataset && !datasets.some(({ id }) => id === dataset)
      ? [...datasets, { id: dataset, name: dataset }]
      : datasets;
  const change = (index: number, pair: Pair) =>
    setWritten(pairs.map((item, other) => (other === index ? pair : item)));
  return (
    <ModalForm
      title={t(
        relationship ? "semanticsEditRelationship" : "semanticsAddRelationship",
      )}
      className="semantics-form"
      submitLabel={t(relationship ? "save" : "add")}
      disabled={!dataset || !complete}
      onSubmit={async () => {
        const next: Relationship = {
          name: relationship?.name ?? relationshipName(dataset, others),
          dataset,
          columns: matched,
        };
        try {
          const match = await acceptedMatch(worktree, output, next);
          await onSave(next);
          if (match) onMatch(next, match);
        } catch (error) {
          throw translatedError(t, error);
        }
      }}
      onClose={onClose}
    >
      <p>{t("semanticsRelationshipHint")}</p>
      {datasets.length || relationship ? (
        <label className="field">
          <span>{t("semanticsPublishedDataset")}</span>
          <select
            required
            data-autofocus
            value={dataset}
            onChange={(event) => {
              setDataset(event.target.value);
              setWritten(null);
            }}
          >
            <option value="" disabled>
              {t("semanticsChooseDataset")}
            </option>
            {listed.map(({ id, name }) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <p className="notice warning">{t("semanticsNoOtherDataset")}</p>
      )}
      {target.error && (
        <p className="notice error" role="alert">
          {target.error}
        </p>
      )}
      {target.data &&
        (known.length ? (
          <fieldset className="semantics-pairs">
            <legend>{t("semanticsMatchingColumns")}</legend>
            {pairs.map(([own, other], index) => (
              <div key={index}>
                <PairSelect
                  label={`${t("semanticsThisDataset")} ${index + 1}`}
                  columns={columns}
                  value={own}
                  taken={pairs.map(([name]) => name)}
                  onChange={(name) => change(index, [name, other])}
                />
                <span aria-hidden="true">=</span>
                <PairSelect
                  label={`${target.data!.name} ${index + 1}`}
                  columns={known}
                  value={other}
                  taken={pairs.map(([, name]) => name)}
                  onChange={(name) => change(index, [own, name])}
                />
                {pairs.length > 1 && (
                  <button
                    type="button"
                    className="icon"
                    aria-label={fill(t("removeListValue"), {
                      item: own || other || String(index + 1),
                    })}
                    onClick={() =>
                      setWritten(pairs.filter((_, item) => item !== index))
                    }
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                )}
              </div>
            ))}
            <button
              type="button"
              className="text-button"
              onClick={() => setWritten([...pairs, ["", ""]])}
            >
              <Plus size={13} aria-hidden="true" />
              {t("addColumn")}
            </button>
          </fieldset>
        ) : (
          <p className="notice warning">
            {t("error_published_dataset_waiting")}
          </p>
        ))}
    </ModalForm>
  );
}

/** The columns that most likely match: the key of the other dataset, or a shared name. */
function likelyPairs(
  columns: Column[],
  target: PublishedDataset | null,
): Pair[] {
  if (!target) return [];
  const own = new Set(columns.map(({ name }) => name));
  if (target.grain.length && target.grain.every((name) => own.has(name)))
    return target.grain.map((name) => [name, name]);
  const shared = target.columns.find(({ name }) => own.has(name))?.name ?? "";
  return [[shared, shared]];
}

function PairSelect({
  label,
  columns,
  value,
  taken,
  onChange,
}: {
  label: string;
  columns: Column[];
  value: string;
  taken: string[];
  onChange: (name: string) => void;
}) {
  const t = useT();
  const names = columns.map(({ name }) => name);
  return (
    <select
      required
      aria-label={label}
      value={value}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="" disabled>
        {t("semanticsChooseColumn")}
      </option>
      {(value && !names.includes(value) ? [value, ...names] : names)
        .filter((name) => name === value || !taken.includes(name))
        .map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
    </select>
  );
}
