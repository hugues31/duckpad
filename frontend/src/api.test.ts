import { afterEach, expect, it, vi } from "vitest";
import { api, onSessionExpired, signedIn } from "./api";

afterEach(() => vi.unstubAllGlobals());

const refused = () => new Response("{}", { status: 401 });

it("ends the session only for refusals of requests sent since the latest sign-in", async () => {
  let answer!: (response: Response) => void;
  const fetch = vi.fn(
    () => new Promise<Response>((resolve) => (answer = resolve)),
  );
  vi.stubGlobal("fetch", fetch);
  const expired = vi.fn();
  const stop = onSessionExpired(expired);
  // A poll sent with the ended session is refused after the user signed in again.
  const poll = api("/worktrees/branch");
  signedIn();
  answer(refused());
  await expect(poll).rejects.toMatchObject({ status: 401 });
  expect(expired).not.toHaveBeenCalled();

  const later = api("/worktrees/branch");
  answer(refused());
  await expect(later).rejects.toMatchObject({ status: 401 });
  expect(expired).toHaveBeenCalledOnce();
  stop();
});
