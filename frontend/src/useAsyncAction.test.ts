// @vitest-environment happy-dom
import { act, cleanup, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { I18n } from "./i18n";
import fr from "./locales/fr.json";
import { useAsyncAction } from "./useAsyncAction";

function deferred<T = void>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

afterEach(cleanup);

describe("useAsyncAction", () => {
  it("is pending while the action runs and reports success", async () => {
    const { result } = renderHook(() => useAsyncAction());
    const action = deferred();
    let outcome!: Promise<boolean>;
    act(() => {
      outcome = result.current.run(() => action.promise);
    });
    expect(result.current.pending).toBe(true);

    await act(async () => action.resolve());
    await expect(outcome).resolves.toBe(true);
    expect(result.current).toMatchObject({ pending: false, error: "" });
  });

  it("reports the error message of a failed action", async () => {
    const { result } = renderHook(() => useAsyncAction());
    let outcome!: boolean;
    await act(async () => {
      outcome = await result.current.run(async () => {
        throw new Error("Branch already exists");
      });
    });
    expect(outcome).toBe(false);
    expect(result.current).toMatchObject({
      pending: false,
      error: "Branch already exists",
    });
  });

  it("reports a coded refusal in the interface language", async () => {
    const french = ({ children }: { children: ReactNode }) =>
      createElement(
        I18n.Provider,
        { value: { language: "fr", setLanguage: () => {} } },
        children,
      );
    const { result } = renderHook(() => useAsyncAction(), { wrapper: french });
    await act(async () => {
      await result.current.run(() =>
        Promise.reject(
          new ApiError("This Job is already running", 409, {
            code: "job_busy",
          }),
        ),
      );
    });
    expect(result.current.error).toBe(fr.error_job_busy);
  });

  it("clears the previous error when the action runs again", async () => {
    const { result } = renderHook(() => useAsyncAction());
    await act(async () => {
      await result.current.run(() => Promise.reject(new Error("Offline")));
    });
    const retry = deferred();
    act(() => {
      void result.current.run(() => retry.promise);
    });
    expect(result.current).toMatchObject({ pending: true, error: "" });
    await act(async () => retry.resolve());
    expect(result.current.error).toBe("");
  });

  it("keeps run stable across renders", async () => {
    const { result, rerender } = renderHook(() => useAsyncAction());
    const run = result.current.run;
    await act(async () => {
      await run(() => Promise.reject(new Error("Offline")));
    });
    rerender();
    expect(result.current.run).toBe(run);
  });
});

it("does not submit twice before React paints pending state", async () => {
  const { result } = renderHook(() => useAsyncAction());
  const request = deferred();
  let calls = 0;
  const action = () => {
    calls++;
    return request.promise;
  };
  let first!: Promise<boolean>;
  let second!: Promise<boolean>;
  act(() => {
    first = result.current.run(action);
    second = result.current.run(action);
  });
  expect(calls).toBe(1);
  await expect(second).resolves.toBe(false);
  await act(async () => request.resolve());
  await expect(first).resolves.toBe(true);
});
