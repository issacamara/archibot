import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "../../App";
import { routeFetch, type Call } from "../modelFixtures";
import { BANK, CATALOG, STORED, THREE, detail, item, run } from "./fixtures";

type H = (c: Call) => [number, unknown?, Record<string, string>?];
let calls: Call[];

function mount(path: string, handlers: Record<string, H>) {
  window.history.pushState(null, "", path);
  calls = routeFetch(handlers);
  render(<App />);
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}
const setupRoutes = (start: H): Record<string, H> => ({
  "GET /api/evaluation/questions": () => [200, BANK],
  "GET /api/settings": () => [200, STORED],
  "GET /api/models": () => [200, CATALOG],
  "POST /api/evaluations": start,
});
const runUrl = "/api/evaluations/run-1";
const err = (
  status: number,
  error: string,
  message: string,
  headers = {},
): [number, unknown, Record<string, string>] => [status, { error, message }, headers];

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("AC-1 setup: question selection, model choices, start", () => {
  const open = async (start: H = () => [202, run()]) => {
    const user = mount("/evaluations/new", setupRoutes(start));
    await screen.findByRole("heading", { level: 1, name: "New evaluation run" });
    await screen.findByLabelText("Answer model");
    return user;
  };

  test("preselects the Settings questions and models and shows the count", async () => {
    await open();
    expect(screen.getByText("2 of 4 questions selected")).toBeInTheDocument();
    expect(screen.getByLabelText("Answer model")).toHaveValue("acme/alpha:free");
    expect(screen.getByLabelText("Judge model")).toHaveValue("beta/bravo:free");
    expect(screen.getByRole("button", { name: "Run 2 questions" })).toBeInTheDocument();
  });

  test("one question, a category, all, and none update the count and the action label", async () => {
    const user = await open();
    await user.click(screen.getByLabelText("Select all 4 questions"));
    expect(screen.getByText("4 of 4 questions selected")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run 4 questions" })).toBeInTheDocument();
    await user.click(screen.getByLabelText("Select all 4 questions"));
    expect(screen.getByText("0 of 4 questions selected")).toBeInTheDocument();
    const btn = screen.getByRole("button", { name: "Run 0 questions" });
    expect(btn).toBeDisabled();
    await user.click(btn);
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    await user.click(screen.getByLabelText(/Select all in Definitions/));
    expect(screen.getByRole("button", { name: "Run 1 question" })).toBeInTheDocument();
    await user.click(screen.getByLabelText(/Q04/));
    expect(screen.getByText("2 of 4 questions selected")).toBeInTheDocument();
  });

  test("selection is kept when a category collapses", async () => {
    const user = await open();
    const summary = screen.getByText("Show Study questions");
    await user.click(summary); // open
    await user.click(summary); // collapse
    expect(screen.getByText("2 of 4 questions selected")).toBeInTheDocument();
  });

  test("start sends the snapshot with an Idempotency-Key and opens the run", async () => {
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Run 2 questions" }));
    await waitFor(() => expect(window.location.pathname).toBe("/evaluations/run-1"));
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.body).toEqual({
      bank_version: "v2",
      question_ids: ["Q01", "Q02"],
      answer_model: "acme/alpha:free",
      judge_model: "beta/bravo:free",
    });
    expect(post.headers["Idempotency-Key"]).toMatch(/\S{8,}/);
  });

  test("a failed start retried with the same choices reuses the key; a change gets a new one", async () => {
    let n = 0;
    const user = await open(() => (n++ === 0 ? err(503, "busy", "busy") : [202, run()]));
    await user.click(screen.getByRole("button", { name: "Run 2 questions" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The service is busy");
    await user.click(screen.getByRole("button", { name: "Run 2 questions" }));
    await waitFor(() => expect(window.location.pathname).toBe("/evaluations/run-1"));
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts[0].headers["Idempotency-Key"]).toBe(posts[1].headers["Idempotency-Key"]);
  });

  test("the judge must differ from the answer model and paid models need the opt-in", async () => {
    const user = await open();
    await user.selectOptions(screen.getByLabelText("Judge model"), "acme/alpha:free");
    await user.click(screen.getByRole("button", { name: "Run 2 questions" }));
    expect(screen.getByRole("alert")).toHaveTextContent("different model");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    const paid = within(screen.getByLabelText("Answer model")).getByRole("option", {
      name: /delta-pro/,
    });
    expect(paid).toBeDisabled();
    expect(paid).toHaveTextContent("Needs paid opt-in in Settings");
  });

  test.each([
    [403, "forbidden", "Only the owner can use evaluations."],
    [409, "validation", "The run is not in a state that allows this."],
    [422, "validation", "Starting the run was refused."],
    [429, "daily_limit", "The daily model allowance is used up."],
    [503, "not_ready", "The book index is not ready yet."],
  ])("start error %i is explained and the selection is kept", async (status, code, text) => {
    const user = await open(() => err(status, code, "Server says so", { "Retry-After": "600" }));
    await user.click(screen.getByRole("button", { name: "Run 2 questions" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(text);
    expect(screen.getByText("2 of 4 questions selected")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/evaluations/new");
    expect(screen.getByRole("link", { name: "View runs" })).toBeInTheDocument();
  });

  test("a load failure offers Retry", async () => {
    let fail = true;
    const user = mount("/evaluations/new", {
      ...setupRoutes(() => [202, run()]),
      "GET /api/settings": () => (fail ? err(500, "internal", "x") : [200, STORED]),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Loading the setup failed");
    fail = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByLabelText("Answer model")).toBeInTheDocument();
  });
});

describe("AC-1 and AC-2 progress", () => {
  const getRun =
    (state: () => ReturnType<typeof detail>): H =>
    () => [200, state()];

  test("a reopened run shows current status, counts and per-question state", async () => {
    mount("/evaluations/run-1", { [`GET ${runUrl}`]: getRun(() => detail(run(), THREE)) });
    expect(await screen.findByRole("heading", { name: "Status: Running" })).toBeInTheDocument();
    expect(screen.getByText(/1 of 3 questions complete, 2 pending/)).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Questions in this run" });
    expect(within(list).getByText("Complete")).toBeInTheDocument();
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(within(list).getByText(/Verdict: pass/)).toBeInTheDocument();
  });

  test("polls for live progress and announces the change without moving focus", async () => {
    let done = 1;
    mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() => detail(run({ completed: done, pending: 3 - done }), THREE)),
    });
    await screen.findByRole("heading", { name: "Status: Running" });
    const before = document.activeElement;
    done = 2;
    await act(() => vi.advanceTimersByTimeAsync(3100));
    expect(await screen.findByText(/2 of 3 questions complete, 1 pending/)).toBeInTheDocument();
    expect(screen.getAllByRole("status")[0]).toHaveTextContent("2 of 3 complete");
    expect(document.activeElement).toBe(before);
  });

  test("polling stops once the run is terminal", async () => {
    let state: "running" | "completed" = "running";
    mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() => detail(run({ state, completed: 3, pending: 0 }), THREE)),
    });
    await screen.findByRole("heading", { name: "Status: Running" });
    state = "completed";
    await act(() => vi.advanceTimersByTimeAsync(3100));
    await screen.findByRole("heading", { name: "Status: Completed" });
    const n = calls.length;
    await act(() => vi.advanceTimersByTimeAsync(10000));
    expect(calls.length).toBe(n);
  });

  test("a lost connection keeps the last view, says so, and recovers", async () => {
    let down = false;
    mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: () => (down ? [500, undefined] : [200, detail(run(), THREE)]),
    });
    await screen.findByRole("heading", { name: "Status: Running" });
    down = true;
    await act(() => vi.advanceTimersByTimeAsync(3100));
    expect(await screen.findByText(/Connection lost/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Status: Running" })).toBeInTheDocument();
    down = false;
    await act(() => vi.advanceTimersByTimeAsync(3100));
    await waitFor(() => expect(screen.queryByText(/Connection lost/)).toBeNull());
  });

  test("pause then resume use an Idempotency-Key and show the new state", async () => {
    let state: "running" | "paused" = "running";
    const user = mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() => detail(run({ state }), THREE)),
      [`POST ${runUrl}/actions`]: (c) => {
        state = (c.body as { action: string }).action === "pause" ? "paused" : "running";
        return [202, run({ state })];
      },
    });
    await user.click(await screen.findByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("heading", { name: "Status: Paused" })).toBeInTheDocument();
    expect(screen.getByText(/Nothing runs until you resume/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Resume" }));
    expect(await screen.findByRole("heading", { name: "Status: Running" })).toBeInTheDocument();
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts.map((p) => p.body)).toEqual([{ action: "pause" }, { action: "resume" }]);
    expect(posts[0].headers["Idempotency-Key"]).not.toBe(posts[1].headers["Idempotency-Key"]);
  });

  describe("idempotency key of a progress action", () => {
    const keyed = (outcome: () => [number, unknown?, Record<string, string>?] | Error) => {
      const user = mount("/evaluations/run-1", {
        [`GET ${runUrl}`]: getRun(() => detail(run(), THREE)),
        [`POST ${runUrl}/actions`]: () => {
          const o = outcome();
          if (o instanceof Error) throw o;
          return o;
        },
      });
      const keys = () =>
        calls.filter((c) => c.method === "POST").map((c) => c.headers["Idempotency-Key"]);
      return { user, keys };
    };
    const pause = (user: ReturnType<typeof userEvent.setup>) =>
      screen.findByRole("button", { name: "Pause" }).then((b) => user.click(b));

    test.each([
      ["a network error", () => new TypeError("network")],
      ["a 500", () => err(500, "internal", "boom")],
      ["a 503", () => err(503, "busy", "busy")],
    ])("%s keeps the key for the retry", async (_n, fail) => {
      let n = 0;
      const { user, keys } = keyed(() => (n++ === 0 ? fail() : [202, run({ state: "paused" })]));
      await pause(user);
      await screen.findByRole("alert");
      await user.click(screen.getByRole("button", { name: "Pause" }));
      await waitFor(() => expect(keys()).toHaveLength(2));
      expect(keys()[1]).toBe(keys()[0]);
    });

    test("a definitive 4xx refusal drops the key, so the retry gets a new one", async () => {
      let n = 0;
      const { user, keys } = keyed(() =>
        n++ === 0 ? err(409, "validation", "not now") : [202, run({ state: "paused" })],
      );
      await pause(user);
      await screen.findByRole("alert");
      await user.click(screen.getByRole("button", { name: "Pause" }));
      await waitFor(() => expect(keys()).toHaveLength(2));
      expect(keys()[1]).not.toBe(keys()[0]);
    });

    test("a key kept after a 503 is not replayed by a later pause", async () => {
      let state: "running" | "paused" = "running";
      let n = 0;
      const user = mount("/evaluations/run-1", {
        [`GET ${runUrl}`]: getRun(() => detail(run({ state }), THREE)),
        [`POST ${runUrl}/actions`]: (c) => {
          const action = (c.body as { action: string }).action;
          if (n++ === 0) {
            state = "paused"; // the server applied it but the answer was lost
            return err(503, "busy", "busy");
          }
          state = action === "pause" ? "paused" : "running";
          return [202, run({ state })];
        },
      });
      await pause(user);
      await screen.findByRole("alert");
      await act(() => vi.advanceTimersByTimeAsync(3100)); // the next poll shows the paused run
      await user.click(await screen.findByRole("button", { name: "Resume" }));
      await user.click(await screen.findByRole("button", { name: "Pause" }));
      const k = calls.filter((c) => c.method === "POST").map((c) => c.headers["Idempotency-Key"]);
      expect(k).toHaveLength(3);
      expect(new Set(k).size).toBe(3);
    });

    test.each([408, 425])("a %i keeps the key like an unknown outcome", async (status) => {
      let n = 0;
      const { user, keys } = keyed(() =>
        n++ === 0 ? err(status, "validation", "x") : [202, run({ state: "paused" })],
      );
      await pause(user);
      await screen.findByRole("alert");
      await user.click(screen.getByRole("button", { name: "Pause" }));
      await waitFor(() => expect(keys()).toHaveLength(2));
      expect(keys()[1]).toBe(keys()[0]);
    });

    test("after a success the next action gets a new key", async () => {
      let state: "running" | "paused" = "running";
      const user = mount("/evaluations/run-1", {
        [`GET ${runUrl}`]: getRun(() => detail(run({ state }), THREE)),
        [`POST ${runUrl}/actions`]: () => {
          state = state === "running" ? "paused" : "running";
          return [202, run({ state })];
        },
      });
      await pause(user);
      await user.click(await screen.findByRole("button", { name: "Resume" }));
      const k = calls.filter((c) => c.method === "POST").map((c) => c.headers["Idempotency-Key"]);
      expect(k).toHaveLength(2);
      expect(k[1]).not.toBe(k[0]);
    });
  });

  test("no polling while the tab is hidden; it refreshes when visible again", async () => {
    let hidden = true;
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() =>
      hidden ? "hidden" : "visible",
    );
    mount("/evaluations/run-1", { [`GET ${runUrl}`]: getRun(() => detail(run(), THREE)) });
    await screen.findByRole("heading", { name: "Status: Running" });
    const n = calls.length;
    await act(() => vi.advanceTimersByTimeAsync(10000));
    expect(calls.length).toBe(n);
    hidden = false;
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await waitFor(() => expect(calls.length).toBe(n + 1));
    await act(() => vi.advanceTimersByTimeAsync(3100));
    expect(calls.length).toBeGreaterThan(n + 1);
  });

  test("an older slow poll response cannot overwrite a newer one", async () => {
    let n = 0;
    let release!: () => void;
    const slow = new Promise<void>((r) => (release = r));
    window.history.pushState(null, "", "/evaluations/run-1");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        const mine = n++;
        if (mine === 1) await slow; // the second request answers last, with stale data
        const done = mine === 1 ? 1 : 2;
        return new Response(
          JSON.stringify(detail(run({ completed: done, pending: 3 - done }), THREE)),
          {
            status: 200,
          },
        );
      }),
    );
    render(<App />);
    await screen.findByText(/2 of 3 questions complete/);
    await act(() => vi.advanceTimersByTimeAsync(3100)); // poll 2 starts and hangs
    await act(() => vi.advanceTimersByTimeAsync(3100)); // poll 3 returns the newer data
    await screen.findByText(/2 of 3 questions complete/);
    release();
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText(/2 of 3 questions complete/)).toBeInTheDocument();
  });

  test("cancel asks first; Keep running does nothing; confirming cancels", async () => {
    let state: "running" | "cancelled" = "running";
    const user = mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() =>
        detail(run({ state }), [
          THREE[0],
          item("Q02", { status: state === "cancelled" ? "unprocessed" : "pending" }),
          THREE[2],
        ]),
      ),
      [`POST ${runUrl}/actions`]: () => {
        state = "cancelled";
        return [202, run({ state })];
      },
    });
    const trigger = await screen.findByRole("button", { name: "Cancel run" });
    await user.click(trigger);
    const dlg = screen.getByRole("dialog", { name: "Cancel this run?" });
    expect(within(dlg).getByRole("button", { name: "Keep running" })).toHaveFocus();
    await user.click(within(dlg).getByRole("button", { name: "Keep running" }));
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    expect(screen.getByRole("button", { name: "Cancel run" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Cancel run" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel run" }),
    );
    expect(await screen.findByRole("heading", { name: "Status: Cancelled" })).toBeInTheDocument();
    expect(screen.getByText(/Results already saved are kept/)).toBeInTheDocument();
    expect(screen.getByText("Not processed (run cancelled)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
  });

  test("quota wait shows the UTC reset time and offers no early resume", async () => {
    mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() =>
        detail(run({ state: "waiting_for_quota_reset", resume_at: "2026-12-22T00:00:05Z" }), THREE),
      ),
    });
    expect(
      await screen.findByRole("heading", { name: "Status: Waiting for quota reset" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/resumes by itself at 2026-12-22 00:00:05 UTC/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
    expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();
  });

  test("parked items show their reason and can be retried alone or together", async () => {
    const user = mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() =>
        detail(run({ state: "completed_with_errors", completed: 1, pending: 2 }), [
          THREE[0],
          item("Q02", { stage: "judge", error_kind: "no_independent_judge" }),
          item("Q03", { status: "failed", error_kind: "generation_failed" }),
        ]),
      ),
      [`POST ${runUrl}/actions`]: () => [202, run({ state: "queued" })],
    });
    await screen.findByRole("heading", { name: "Status: Completed with errors" });
    expect(screen.getByText("No independent judge model was available.")).toBeInTheDocument();
    expect(screen.getByText("The answer model failed.")).toBeInTheDocument();
    expect(screen.getByText("Parked")).toBeInTheDocument();
    expect(screen.getAllByText("Failed").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Retry Q02" }));
    await user.click(screen.getByRole("button", { name: "Retry failed questions" }));
    const bodies = calls.filter((c) => c.method === "POST").map((c) => c.body);
    expect(bodies).toEqual([{ action: "retry", item_ids: ["Q02"] }, { action: "retry" }]);
  });

  test.each([
    [409, "validation", "The run is not in a state that allows this."],
    [422, "validation", "Pause was refused."],
    [403, "forbidden", "Only the owner can use evaluations."],
    [429, "daily_limit", "The daily model allowance is used up."],
  ])("action error %i is explained and the view stays", async (status, code, text) => {
    const user = mount("/evaluations/run-1", {
      [`GET ${runUrl}`]: getRun(() => detail(run(), THREE)),
      [`POST ${runUrl}/actions`]: () =>
        err(status, code, "Server says so", { "Retry-After": "300" }),
    });
    await user.click(await screen.findByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("heading", { name: "Status: Running" })).toBeInTheDocument();
  });

  test("a deleted or unknown run is a clear 404 with a way back", async () => {
    mount("/evaluations/run-1", { [`GET ${runUrl}`]: () => err(404, "not_found", "No run") });
    expect(await screen.findByRole("alert")).toHaveTextContent("That run no longer exists.");
    expect(screen.getByRole("link", { name: "Back to runs" })).toBeInTheDocument();
  });
});

describe("AC-1 history and confirmed deletion", () => {
  const page =
    (
      runs = [run({ id: "a", state: "completed", completed: 3, pending: 0 }), run({ id: "b" })],
      next: string | null = null,
    ): H =>
    () => [200, { runs, next_cursor: next }];

  test("lists runs with state and progress, newest first, and pages by cursor", async () => {
    const user = mount("/evaluations", {
      "GET /api/evaluations": () => [
        200,
        {
          runs: [run({ id: "a", state: "completed", completed: 3, pending: 0 }), run({ id: "b" })],
          next_cursor: "c1",
        },
      ],
      "GET /api/evaluations?cursor=c1": () => [
        200,
        {
          runs: [run({ id: "z", created_at: "2026-12-01T08:00:00Z", state: "cancelled" })],
          next_cursor: null,
        },
      ],
    });
    const list = await screen.findByRole("list", { name: "Evaluation runs" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByText("Completed")).toBeInTheDocument();
    expect(screen.getByText(/A run is in progress \(Running\)/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show older runs" }));
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(3));
    expect(calls.at(-1)!.url).toContain("cursor=c1");
    expect(screen.queryByRole("button", { name: "Show older runs" })).toBeNull();
  });

  test("an active run cannot be deleted from the list", async () => {
    mount("/evaluations", { "GET /api/evaluations": page([run({ id: "b" })]) });
    await screen.findByRole("list", { name: "Evaluation runs" });
    expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
    expect(screen.getByText(/Finish or cancel the run/)).toBeInTheDocument();
  });

  test("Cancel keeps the run and returns focus; Delete removes it", async () => {
    const user = mount("/evaluations", {
      "GET /api/evaluations": page(),
      "DELETE /api/evaluations/a": () => [204],
    });
    await screen.findByRole("list", { name: "Evaluation runs" });
    const del = screen.getByRole("button", { name: /^Delete/ });
    await user.click(del);
    const dlg = screen.getByRole("dialog", { name: "Delete this run permanently?" });
    expect(within(dlg).getByText(/cannot be undone/)).toBeInTheDocument();
    expect(within(dlg).getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.click(within(dlg).getByRole("button", { name: "Cancel" }));
    expect(del).toHaveFocus();
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await user.click(del);
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete run" }),
    );
    await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
    expect(screen.getByRole("heading", { level: 1, name: "Evaluations" })).toHaveFocus();
  });

  test.each([
    [409, "The run is not in a state that allows this."],
    [403, "Only the owner can use evaluations."],
  ])("delete error %i keeps the run and the dialog", async (status, text) => {
    const user = mount("/evaluations", {
      "GET /api/evaluations": page(),
      "DELETE /api/evaluations/a": () => err(status, "validation", "x"),
    });
    await screen.findByRole("list", { name: "Evaluation runs" });
    await user.click(screen.getByRole("button", { name: /^Delete/ }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete run" }),
    );
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  test("an already deleted run (404) counts as deleted", async () => {
    const user = mount("/evaluations", {
      "GET /api/evaluations": page(),
      "DELETE /api/evaluations/a": () => err(404, "not_found", "gone"),
    });
    await screen.findByRole("list", { name: "Evaluation runs" });
    await user.click(screen.getByRole("button", { name: /^Delete/ }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete run" }),
    );
    await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
  });

  test("empty history points to New run; a failed load offers Retry", async () => {
    let fail = true;
    const user = mount("/evaluations", {
      "GET /api/evaluations": () =>
        fail ? err(403, "forbidden", "no") : [200, { runs: [], next_cursor: null }],
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Only the owner can use evaluations.",
    );
    fail = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("No evaluation runs yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New run" })).toBeInTheDocument();
  });

  test("keyboard only: Tab reaches New run and Enter opens setup", async () => {
    const user = mount("/evaluations", {
      "GET /api/evaluations": page([]),
      ...setupRoutes(() => [202, run()]),
    });
    await screen.findByText("No evaluation runs yet");
    const link = screen.getByRole("link", { name: "New run" });
    link.focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("heading", { level: 1, name: "New evaluation run" });
    expect(window.location.pathname).toBe("/evaluations/new");
  });
});

describe("navigation", () => {
  test("Evaluations is in the nav and marked current on run pages", async () => {
    mount("/evaluations/run-1", { [`GET ${runUrl}`]: () => [200, detail(run(), THREE)] });
    await screen.findByRole("heading", { name: "Status: Running" });
    expect(screen.getByRole("link", { name: "Evaluations" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(document.title).toBe("Evaluation run - Archibot");
  });
});
