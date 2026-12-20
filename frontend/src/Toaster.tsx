import { useEffect, useState, type CSSProperties } from "react";
import { CircleAlert, CircleCheck, Info, TriangleAlert, X } from "lucide-react";
import { useT } from "./i18n";
import {
  dismissToast,
  pauseToasts,
  useToasts,
  type Toast,
  type ToastTone,
} from "./toasts";

const ICONS: Record<ToastTone, typeof Info> = {
  success: CircleCheck,
  info: Info,
  warning: TriangleAlert,
  error: CircleAlert,
};

/** The toasts of the signed-in workspace, newest at the bottom. */
export function Toaster() {
  const t = useT();
  const toasts = useToasts();
  const [pointed, setPointed] = useState(false);
  const [focused, setFocused] = useState(false);
  const [hidden, setHidden] = useState(document.hidden);
  const paused = pointed || focused || hidden;
  useEffect(() => {
    const update = () => setHidden(document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);
  useEffect(() => {
    pauseToasts(paused);
    // Toasts shown while this page is closed count down again.
    return () => pauseToasts(false);
  }, [paused]);
  // A pointer that leaves with the last toast must not keep the next ones paused.
  const empty = !toasts.some((item) => !item.leaving);
  if (empty && (pointed || focused)) {
    setPointed(false);
    setFocused(false);
  }
  if (!toasts.length) return null;
  return (
    <section
      className="toaster"
      aria-label={t("notifications")}
      data-paused={paused || undefined}
      onPointerEnter={(event) =>
        setPointed(event.pointerType === "mouse" || event.pointerType === "pen")
      }
      onPointerLeave={() => setPointed(false)}
      onFocus={() => setFocused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null))
          setFocused(false);
      }}
    >
      {toasts.map((item) => (
        <ToastCard key={item.id} toast={item} />
      ))}
    </section>
  );
}

function ToastCard({ toast }: { toast: Toast }) {
  const t = useT();
  const Icon = ICONS[toast.tone];
  return (
    <div
      className={`toast-slot${toast.leaving ? " leaving" : ""}`}
      aria-hidden={toast.leaving || undefined}
      inert={toast.leaving}
    >
      <div className="toast-clip">
        <div
          className={`toast ${toast.tone}`}
          role={toast.tone === "error" ? "alert" : "status"}
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            event.stopPropagation();
            dismissToast(toast.id);
          }}
        >
          <span className="toast-icon" aria-hidden="true">
            <Icon size={15} strokeWidth={2.25} />
          </span>
          <div className="toast-text">
            <p className="toast-message">
              {toast.message}
              {toast.repeats > 1 && (
                <span className="toast-repeats">×{toast.repeats}</span>
              )}
            </p>
            {toast.description && (
              <p className="toast-description">{toast.description}</p>
            )}
          </div>
          {toast.action && (
            <button
              className="text-button toast-action"
              onClick={() => {
                dismissToast(toast.id);
                toast.action!.run();
              }}
            >
              {toast.action.label}
            </button>
          )}
          <button
            className="icon toast-close"
            title={t("close")}
            aria-label={t("close")}
            onClick={() => dismissToast(toast.id)}
          >
            <X size={14} aria-hidden="true" />
          </button>
          {/* Restarts with each showing; pauses with the countdown it pictures. */}
          <span
            key={toast.shown}
            className="toast-timer"
            aria-hidden="true"
            style={
              { "--toast-duration": `${toast.duration}ms` } as CSSProperties
            }
          />
        </div>
      </div>
    </div>
  );
}
