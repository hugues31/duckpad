import {
  AlertTriangle,
  ArrowUp,
  BookmarkPlus,
  CircleCheck,
  Loader2,
  Plug,
  Square,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import AnswerCard from "./AnswerCard";
import { streamEvents } from "./api";
import type { AssistantOptions } from "./assistantTypes";
import Filled from "./Filled";
import { useT, type TranslationKey } from "./i18n";
import { ModalForm } from "./modals";
import { errorMessage } from "./problems";
import {
  canEditDataset,
  notifyPublishedDatasetsChanged,
  type PublishedDataset,
} from "./publishedDatasets";
import {
  changedAnswer,
  questionUrl,
  verifyQuestion,
  type Answer,
  type QuestionEvent,
  type VerifiedQuestion,
} from "./questions";
import { useWorkspace } from "./shell";
import { toast } from "./toasts";
import { useApiResource } from "./useApiResource";
import { fill } from "./variables";
import VerifiedQuestions from "./VerifiedQuestions";

/** The limit of src/duckpad/semantics.py. */
export const MAX_QUESTION_LENGTH = 500;

const STEPS: Record<string, TranslationKey> = {
  search_catalog: "questionSearching",
  describe_dataset: "questionReading",
  column_values: "questionReading",
  query_catalog: "questionComputing",
};

type Reply = Extract<QuestionEvent, { type: "done" }> & {
  question: string;
  /** The data changed between the answer and its verification. */
  outdated?: boolean;
  saved?: boolean;
};

/**
 * Ask a dataset what an agent would: the model gets the tools of the catalog
 * and nothing about this page. An editor keeps the questions it answers well.
 */
export default function TryQuestion({
  dataset,
  environment,
  opened,
}: {
  dataset: PublishedDataset;
  environment: string;
  /** The question named in the URL: "" puts the cursor in the field. */
  opened: string | null;
}) {
  const t = useT();
  const options = useApiResource<AssistantOptions>("/assistant/options");
  // The URL names a verified question to open, or any other one to ask here.
  const [verified] = useState(() =>
    dataset.questions.some(({ question }) => question === opened)
      ? opened
      : null,
  );
  const asking = opened !== null && verified === null;
  const [draft, setDraft] = useState(
    asking ? opened.slice(0, MAX_QUESTION_LENGTH) : "",
  );
  // The verified question whose query someone is correcting.
  const [corrected, setCorrected] = useState<VerifiedQuestion | null>(null);
  const [reply, setReply] = useState<Reply | null>(null);
  const [saving, setSaving] = useState(false);
  const { ask, stop, step } = useQuestion(setReply);
  const field = useRef<HTMLInputElement>(null);
  const pending = step !== null;
  const ready =
    options.data?.enabled &&
    options.data.allow_data &&
    !!options.data.default_model;
  useEffect(() => {
    if (asking && ready) field.current?.focus();
  }, [asking, ready]);
  const editor = canEditDataset(dataset.role);
  const { answer } = reply ?? {};
  const read = answer?.dataset
    ? [answer.dataset]
    : (answer?.datasets.map((source) => source.dataset) ?? []);
  const elsewhere =
    answer && !read.includes(dataset.id)
      ? answer.datasets.find((source) => source.dataset === read[0])
      : undefined;
  return (
    <aside className="question-panel" aria-labelledby="try-question-title">
      <section>
        <h3 id="try-question-title">{t("tryQuestion")}</h3>
        {options.data && !ready ? (
          <Unavailable options={options.data} />
        ) : (
          <form
            className="question-form"
            onSubmit={(event) => {
              event.preventDefault();
              if (draft.trim() && !pending) {
                setReply(null);
                void ask(draft.trim());
              }
            }}
          >
            <input
              ref={field}
              value={draft}
              maxLength={MAX_QUESTION_LENGTH}
              aria-label={t("tryQuestion")}
              placeholder={t("questionPlaceholder")}
              onChange={(event) => setDraft(event.target.value)}
            />
            {pending ? (
              <button
                type="button"
                className="question-send stop"
                title={t("assistantStop")}
                aria-label={t("assistantStop")}
                onClick={stop}
              >
                <Square size={13} aria-hidden="true" />
              </button>
            ) : (
              <button
                className="question-send"
                title={t("questionAsk")}
                aria-label={t("questionAsk")}
                disabled={!ready || !draft.trim()}
              >
                <ArrowUp size={16} aria-hidden="true" />
              </button>
            )}
          </form>
        )}
        {options.error && (
          <p className="notice error" role="alert">
            {options.error}
          </p>
        )}
        {corrected && (
          <p className="question-correcting">
            <Filled
              text={t("questionCorrecting")}
              values={{ question: <strong>{corrected.question}</strong> }}
            />
            <button
              type="button"
              className="icon"
              title={t("questionKeep")}
              aria-label={t("questionKeep")}
              onClick={() => setCorrected(null)}
            >
              <X size={13} aria-hidden="true" />
            </button>
          </p>
        )}
        {pending && (
          <p className="question-step" role="status">
            <Loader2 className="spin" size={13} aria-hidden="true" />
            {fill(t(STEPS[step.tool] ?? "questionThinking"), {
              dataset: step.dataset,
            })}
          </p>
        )}
        {reply && (
          <div className="question-reply" aria-live="polite">
            {reply.error && (
              <p className="notice error" role="alert">
                {reply.error}
              </p>
            )}
            {reply.status === "stopped" && (
              <p className="muted">{t("questionStopped")}</p>
            )}
            {reply.answer ? (
              <AnswerCard
                answer={reply.answer}
                text={reply.outdated ? "" : reply.text}
                environment={environment}
                verified={reply.saved}
                before={
                  (reply.outdated || elsewhere) && (
                    <p className="answer-notice" role="status">
                      <AlertTriangle size={13} aria-hidden="true" />
                      <span>
                        {elsewhere ? (
                          <Filled
                            text={t("questionElsewhere")}
                            values={{
                              dataset: (
                                <Link
                                  to={questionUrl(
                                    elsewhere.dataset,
                                    reply.question,
                                  )}
                                >
                                  {elsewhere.name}
                                </Link>
                              ),
                            }}
                          />
                        ) : (
                          t("error_question_answer_changed")
                        )}
                      </span>
                    </p>
                  )
                }
                actions={
                  reply.saved ? (
                    <span className="answer-saved" role="status">
                      <CircleCheck size={14} aria-hidden="true" />
                      {t("questionSaved")}
                    </span>
                  ) : (
                    editor &&
                    !elsewhere && (
                      <button
                        type="button"
                        className="button primary small"
                        onClick={() => setSaving(true)}
                      >
                        <BookmarkPlus size={14} aria-hidden="true" />
                        {t("questionSave")}
                      </button>
                    )
                  )
                }
              />
            ) : (
              reply.text && (
                <div className="answer-card">
                  <p className="answer-text">{reply.text}</p>
                </div>
              )
            )}
          </div>
        )}
        {ready && (
          <p className="question-tools">
            <Plug size={13} aria-hidden="true" />
            {t("questionTools")}
          </p>
        )}
      </section>
      <VerifiedQuestions
        dataset={dataset}
        environment={environment}
        opened={verified}
        onCorrect={
          editor && ready
            ? (question) => {
                setCorrected(question);
                setReply(null);
                setDraft(question.question);
                field.current?.focus();
              }
            : undefined
        }
      />
      {saving && reply?.answer && (
        <SaveQuestion
          dataset={dataset}
          question={reply.question}
          answer={reply.answer}
          replaced={corrected}
          onChanged={(answer) => setReply({ ...reply, answer, outdated: true })}
          onSaved={() => {
            setReply({ ...reply, saved: true });
            setCorrected(null);
          }}
          onClose={() => setSaving(false)}
        />
      )}
    </aside>
  );
}

/** One question at a time: leaving the page, or asking again, stops the previous one. */
function useQuestion(onReply: (reply: Reply) => void) {
  const t = useT();
  const [step, setStep] = useState<{ tool: string; dataset: string } | null>(
    null,
  );
  const running = useRef<AbortController | null>(null);
  useEffect(() => () => running.current?.abort(), []);
  const stop = useCallback(() => {
    running.current?.abort();
    running.current = null;
    setStep(null);
  }, []);
  const ask = async (question: string) => {
    running.current?.abort();
    const controller = new AbortController();
    running.current = controller;
    setStep({ tool: "", dataset: "" });
    const done = (reply: Partial<Reply>) => {
      if (running.current !== controller) return;
      running.current = null;
      setStep(null);
      onReply({
        type: "done",
        status: "error",
        text: "",
        answer: null,
        error: "",
        ...reply,
        question,
      });
    };
    try {
      await streamEvents<QuestionEvent>(
        "/assistant/question",
        { question },
        (event) => {
          if (event.type === "done") done(event);
          else if (running.current === controller) setStep(event);
        },
        controller.signal,
      );
      done({ error: t("questionInterrupted") });
    } catch (error) {
      done({ error: errorMessage(t, error) });
    }
  };
  return { ask, stop, step };
}

/** What is missing before anyone can ask, and who can set it. */
function Unavailable({ options }: { options: AssistantOptions }) {
  const t = useT();
  const admin = useWorkspace().user.role === "admin";
  const provider = options.enabled && !!options.default_model;
  return (
    <div className="question-unavailable">
      <p>{t(provider ? "questionNoData" : "questionNoProvider")}</p>
      <p>
        {admin ? (
          <Link to="/instance-settings/assistant">{t("questionSetUp")}</Link>
        ) : (
          t("questionAskAdmin")
        )}
      </p>
    </div>
  );
}

/** Keep a question with the project, and its answer on this instance. */
export function SaveQuestion({
  dataset,
  question,
  answer,
  replaced,
  onChanged,
  onSaved,
  onClose,
}: {
  dataset: PublishedDataset;
  question: string;
  answer: Answer;
  /** The verified question that this one takes the place of. */
  replaced?: VerifiedQuestion | null;
  onChanged: (answer: Answer) => void;
  onSaved: () => void;
  onClose: () => void;
}) {
  const t = useT();
  const [text, setText] = useState(question);
  const [closed, setClosed] = useState(replaced?.closed ?? false);
  return (
    <ModalForm
      title={t("questionSave")}
      className="question-save"
      submitLabel={t("save")}
      disabled={!text.trim()}
      onSubmit={async () => {
        try {
          const { waits } = await verifyQuestion(dataset.id, {
            question: text.trim(),
            answer,
            closed,
            replaces: replaced?.question,
          });
          onSaved();
          notifyPublishedDatasetsChanged();
          if (waits) toast.info(t("questionWaits"));
        } catch (error) {
          const current = changedAnswer(error);
          // The new answer shows on the page: nobody verifies what they have not seen.
          if (current) onChanged(current);
          else throw error;
        }
      }}
      onClose={onClose}
    >
      <label className="field">
        <span>{t("question")}</span>
        <textarea
          required
          data-autofocus
          rows={2}
          maxLength={MAX_QUESTION_LENGTH}
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      </label>
      <label className="question-closed">
        <input
          type="checkbox"
          checked={closed}
          onChange={(event) => setClosed(event.target.checked)}
        />
        <span>
          <strong>{t("questionClosed")}</strong>
          <small>{t("questionClosedHint")}</small>
        </span>
      </label>
      <p className="muted">
        {replaced
          ? fill(t("questionReplaces"), { question: replaced.question })
          : t("questionKept")}
      </p>
    </ModalForm>
  );
}
