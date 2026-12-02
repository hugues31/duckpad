/**
 * Replaces `monaco-editor/internal/common/workers.js` for Monaco's language
 * features (see vite.config.ts). The original module also imports every
 * editor contribution. The JSON support loads it lazily, after the editors
 * have started, so those contributions miss their services and turn on
 * features that monacoFeatures.ts leaves out.
 */
import { editor } from "monaco-editor/editor";

interface WorkerOptions extends Omit<
  editor.IInternalWebWorkerOptions,
  "worker"
> {
  label?: string;
  createData?: unknown;
}

export function createWebWorker<T extends object>(
  opts: WorkerOptions,
): editor.MonacoWebWorker<T> {
  const label = opts.label ?? "monaco-editor-worker";
  const getWorker = globalThis.MonacoEnvironment?.getWorker;
  if (!getWorker) throw new Error("MonacoEnvironment.getWorker is not set");
  const worker = Promise.resolve(getWorker("workerMain.js", label)).then(
    (w) => {
      w.postMessage("ignore");
      w.postMessage(opts.createData);
      return w;
    },
  );
  return editor.createWebWorker<T>({
    worker,
    host: opts.host,
    keepIdleModels: opts.keepIdleModels,
  });
}
