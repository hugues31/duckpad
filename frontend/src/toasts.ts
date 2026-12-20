import { useSyncExternalStore } from "react";

/**
 * Toasts report the outcome of an action, or an event, that the page does not
 * show where the user looks: a deletion, the end of a run, a failure. Forms
 * confirm their own saves next to their button instead.
 */
export type ToastTone = "success" | "info" | "warning" | "error";

/** A button offered with a message, such as undoing what it reports. */
export interface ToastAction {
  label: string;
  run: () => void;
}

export interface ToastOptions {
  /** A second, quieter line with the details of the outcome. */
  description?: string;
  action?: ToastAction;
  /**
   * Toasts sharing a key replace each other instead of stacking, such as the
   * outcomes of successive undos. By default, a message replaces itself.
   */
  key?: string;
  /** How long the toast stays, in milliseconds, while nobody points at it. */
  duration?: number;
}

export interface Toast {
  id: number;
  key: string;
  tone: ToastTone;
  message: string;
  description?: string;
  action?: ToastAction;
  duration: number;
  /** How many times in a row the same toast was shown while visible. */
  repeats: number;
  /** Changes whenever the toast is shown again, which restarts its countdown. */
  shown: number;
  /** Dismissed: the toast plays its exit animation before it is removed. */
  leaving: boolean;
}

/** Errors stay longest: they are read, often twice, before acting on them. */
const DURATIONS: Record<ToastTone, number> = {
  success: 5000,
  info: 6000,
  warning: 8000,
  error: 10000,
};
/** Long enough to reach an offered action, such as Undo. */
const ACTION_DURATION = 8000;
/** More toasts make the oldest leave: past three, they hide what they report on. */
export const MAX_TOASTS = 3;
/** The exit animation of a dismissed toast; see toast.css. */
export const EXIT_DURATION = 200;

let toasts: readonly Toast[] = [];
let sequence = 0;
const listeners = new Set<() => void>();
const timers = new Map<number, Countdown>();
const removals = new Map<number, ReturnType<typeof setTimeout>>();
let paused = false;

interface Countdown {
  remaining: number;
  started: number;
  timer?: ReturnType<typeof setTimeout>;
}

function publish(next: readonly Toast[]) {
  toasts = next;
  for (const listener of listeners) listener();
}

function countDown(id: number, countdown: Countdown) {
  countdown.started = Date.now();
  countdown.timer = setTimeout(() => dismissToast(id), countdown.remaining);
}

function stopCountdown(id: number) {
  clearTimeout(timers.get(id)?.timer);
  timers.delete(id);
}

function show(tone: ToastTone, message: string, options: ToastOptions = {}) {
  const key = options.key ?? `${tone}:${message}`;
  const previous = toasts.find((item) => item.key === key);
  if (previous) {
    stopCountdown(previous.id);
    clearTimeout(removals.get(previous.id));
    removals.delete(previous.id);
  }
  const repeated =
    previous &&
    !previous.leaving &&
    previous.tone === tone &&
    previous.message === message &&
    previous.description === options.description;
  const toast: Toast = {
    id: previous?.id ?? ++sequence,
    key,
    tone,
    message,
    description: options.description,
    action: options.action,
    duration:
      options.duration ??
      Math.max(DURATIONS[tone], options.action ? ACTION_DURATION : 0),
    repeats: repeated ? previous.repeats + 1 : 1,
    shown: ++sequence,
    leaving: false,
  };
  const countdown: Countdown = { remaining: toast.duration, started: 0 };
  timers.set(toast.id, countdown);
  if (!paused) countDown(toast.id, countdown);
  publish([...toasts.filter((item) => item.key !== key), toast]);
  // The newest toast is last; the oldest visible ones leave past the limit.
  const visible = toasts.filter((item) => !item.leaving);
  for (const item of visible.slice(0, -MAX_TOASTS)) dismissToast(item.id);
  return toast.id;
}

/** Start the exit of one toast, or of all of them. */
export function dismissToast(id?: number) {
  const leaving = toasts.filter(
    (item) => !item.leaving && (id === undefined || item.id === id),
  );
  if (!leaving.length) return;
  for (const item of leaving) {
    stopCountdown(item.id);
    removals.set(
      item.id,
      setTimeout(() => {
        removals.delete(item.id);
        publish(toasts.filter((other) => other.id !== item.id));
      }, EXIT_DURATION),
    );
  }
  const ids = new Set(leaving.map((item) => item.id));
  publish(
    toasts.map((item) =>
      ids.has(item.id) ? { ...item, leaving: true } : item,
    ),
  );
}

/**
 * Hold every countdown while the user reads or reaches a toast, or looks at
 * another window, and resume each where it stopped.
 */
export function pauseToasts(pause: boolean) {
  if (pause === paused) return;
  paused = pause;
  for (const [id, countdown] of timers) {
    if (pause) {
      clearTimeout(countdown.timer);
      countdown.remaining -= Date.now() - countdown.started;
    } else countDown(id, countdown);
  }
}

/** Remove every toast at once, such as when the page that shows them closes. */
export function clearToasts() {
  for (const id of timers.keys()) stopCountdown(id);
  for (const timer of removals.values()) clearTimeout(timer);
  removals.clear();
  paused = false;
  publish([]);
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

export function useToasts() {
  return useSyncExternalStore(subscribe, () => toasts);
}

/** The message of a failure, whatever was thrown. */
const failure = (error: unknown) =>
  error instanceof Error ? error.message : String(error);

/** Show a toast from anywhere: event handlers, effects and helpers alike. */
export const toast = {
  success: (message: string, options?: ToastOptions) =>
    show("success", message, options),
  info: (message: string, options?: ToastOptions) =>
    show("info", message, options),
  warning: (message: string, options?: ToastOptions) =>
    show("warning", message, options),
  /** Report a failure; an error thrown by an action is shown by its message. */
  error: (error: unknown, options?: ToastOptions) =>
    show("error", failure(error), options),
  dismiss: dismissToast,
};
