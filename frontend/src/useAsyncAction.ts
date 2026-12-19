import { useCallback, useRef, useState } from "react";
import { useT } from "./i18n";
import { errorMessage } from "./problems";

/** Track the pending state and error message, in the interface language, of a user-triggered async action. */
export function useAsyncAction() {
  const t = useT();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const running = useRef(false);
  const run = useCallback(
    async (action: () => Promise<unknown>) => {
      if (running.current) return false;
      running.current = true;
      setPending(true);
      setError("");
      try {
        await action();
        return true;
      } catch (e) {
        setError(errorMessage(t, e));
        return false;
      } finally {
        running.current = false;
        setPending(false);
      }
    },
    [t],
  );
  return { pending, error, setError, run };
}
