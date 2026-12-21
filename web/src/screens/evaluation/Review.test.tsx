import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "../../App";
import { routeFetch, type Call } from "../modelFixtures";
import { NOTE_PAUSE_MS } from "./useReviewSave";
import { ITEM_POLL_MS } from "./EvaluationReview";
import { detail, fullItem, item, reportOf, review, run, tally } from "./fixtures";

type H = (c: Call) => [number, unknown?, Record<string, string>?];
let calls: Call[];

const RUN = "/api/evaluations/run-1";
const ITEM = `${RUN}/items/Q01`;
const PATCH = `${ITEM}/review`;
const err = (
  status: number,
  error: string,
  message: string,
  headers = {},
): [number, unknown, Record<string, string>] => [status, { error, message }, headers];

const SUMMARIES = [
  item("Q01", { stage: "complete", status: "complete", automated: "pass", score: 90 }),
  item("Q02", { stage: "answer" }), // nothing to review yet
  item("Q03", { stage: "complete", status: "complete", automated: "fail", score: 70 }),
];

function open(handlers: Record<string, H>, path = "/evaluations/run-1/items/Q01") {
  window.history.pushState(null, "", path);
  calls = routeFetch({
    [`GET ${RUN}`]: () => [200, detail(run(), SUMMARIES)],
    ...handlers,
  });
  render(<App />);
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}
const patches = () => calls.filter((c) => c.method === "PATCH");
const note = () => screen.getByLabelText("Your note");
const status = () => within(screen.getByRole("main")).getAllByRole("status");
const saveStatus = () =>
  screen.getByText(/saved|Saving|Unsaved|Not saved|Not confirmed/i, { selector: "p[role=status]" });
const settle = () => act(() => vi.advanceTimersByTimeAsync(0));

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("AC-1 item detail: evidence, assessment and review kept apart", () => {
  test("shows the answer, citations, retrieved passages, models and fallback", async () => {
    open({ [`GET ${ITEM}`]: () => [200, fullItem()] });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Review Q01" }),
    ).toBeInTheDocument();
    expect(screen.getByText("What is data governance?")).toBeInTheDocument();
    // Model output is text: the markup in it is shown, never rendered.
    expect(screen.getByText(/<b>authority<\/b>/)).toBeInTheDocument();
    expect(screen.getByText(/Response type:/)).toHaveTextContent("Response type: Answer.");
    const cites = screen.getByRole("list", { name: "Citations in the answer" });
    expect(within(cites).getByText("c0001")).toBeInTheDocument();
    const passages = screen.getByRole("list", { name: "Retrieved passages in rank order" });
    expect(within(passages).getAllByRole("listitem")).toHaveLength(2);
    expect(
      within(passages).getByText(/Rank 1: c0001, similarity 0.912, cited in the answer/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Fallback used\. Answered by gamma\/charlie:free/)).toBeInTheDocument();
    expect(screen.getByText(/Reason: Primary rate limited/)).toBeInTheDocument();
    expect(screen.getByText(/Judge model requested: beta\/bravo:free/)).toBeInTheDocument();
  });

  test("the judge's assessment lists weights, exclusions and justifications, apart from the owner's verdict", async () => {
    open({ [`GET ${ITEM}`]: () => [200, fullItem()] });
    await screen.findByRole("heading", { name: "Automated assessment" });
    const dims = screen.getByRole("list", { name: "Scoring criteria" });
    expect(within(dims).getByText(/Correctness/)).toBeInTheDocument();
    expect(within(dims).getByText(/Weight 35%, 35.0% after adjustment/)).toBeInTheDocument();
    expect(dims).toHaveTextContent("Citation accuracy: not counted (A refusal needs no citation.)");
    expect(within(dims).getByText(/Matches the book\./)).toBeInTheDocument();
    expect(screen.getByText(/Passages the judge relied on: c0001/)).toBeInTheDocument();
    // The review section states both and says which one wins.
    const rev = screen.getByRole("region", { name: "Your review" });
    expect(within(rev).getByText(/Automated outcome: Pass/)).toBeInTheDocument();
    expect(within(rev).getByText(/from automated outcome/)).toBeInTheDocument();
    expect(
      within(rev).getByText(/The rubric and pages below are for your review only/),
    ).toBeInTheDocument();
    expect(within(rev).getByText(/Names authority and control/)).toBeInTheDocument();
    expect(within(rev).getByText(/Suggested pages:/).parentElement).toHaveTextContent("17, 18");
  });

  test("a 79.9999999 score shows 80.0 beside Fail and the reason, not a pass", async () => {
    open({
      [`GET ${ITEM}`]: () => [
        200,
        fullItem(
          "Q01",
          {},
          { automated: "fail", final_verdict: "fail" },
          {
            outcome: "fail",
            score: 79.9999999,
            display_score: 80.0,
            reasons: ["Overall score below 80"],
          },
        ),
      ],
    });
    await screen.findByRole("heading", { name: "Automated assessment" });
    const card = screen.getByRole("region", { name: "Automated assessment" });
    expect(within(card).getByText("Fail")).toBeInTheDocument();
    expect(card).toHaveTextContent(
      /Score: 80\.0 \(exact 79\.9999999\) out of 100\. Reason: Overall score below 80\./,
    );
    expect(card).toHaveTextContent(/applied to the exact score first/);
  });

  test("a critical failure keeps its score and shows its flag", async () => {
    open({
      [`GET ${ITEM}`]: () => [
        200,
        fullItem(
          "Q01",
          {},
          { automated: "fail", final_verdict: "fail" },
          {
            outcome: "fail",
            score: 95,
            display_score: 95,
            critical_flags: ["fabricated citation"],
            reasons: ["Critical failure: fabricated citation"],
          },
        ),
      ],
    });
    const card = await screen.findByRole("region", { name: "Automated assessment" });
    expect(card).toHaveTextContent("Score: 95.0");
    expect(card).toHaveTextContent(
      "Critical failure: fabricated citation. This fails the item at any score.",
    );
  });

  test("a clarification or refusal is a response type, not a grade; needs review has no final verdict", async () => {
    const it = fullItem(
      "Q01",
      {},
      { automated: "needs_review", final_verdict: null },
      {
        outcome: "needs_review",
        score: null,
        display_score: null,
        reasons: ["Judge flagged the case as ambiguous"],
      },
    );
    it.attempts[0].response_type = "clarification";
    open({ [`GET ${ITEM}`]: () => [200, it] });
    await screen.findByRole("heading", { name: "Automated assessment" });
    expect(screen.getByText(/Response type:/)).toHaveTextContent("Response type: Clarification.");
    expect(screen.getByText(/A response type is not a grade/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Automated assessment" })).toHaveTextContent(
      "Score: Not available out of 100",
    );
    expect(screen.getByText(/Not decided/)).toBeInTheDocument();
    expect(screen.getByText(/set your verdict/)).toBeInTheDocument();
  });

  test("a pending or parked question explains why and keeps the review usable", async () => {
    const it = fullItem(
      "Q01",
      {
        status: "pending",
        stage: "judge",
        error_kind: "judge_failed",
        attempts: [fullItem().attempts[0]],
        automated: null,
      },
      { automated: null, final_verdict: null },
    );
    open({ [`GET ${ITEM}`]: () => [200, it] });
    await screen.findByRole("heading", { name: "Automated assessment" });
    expect(screen.getByText("Not graded yet")).toBeInTheDocument();
    expect(
      screen.getAllByText(/The judge model could not grade this answer\./).length,
    ).toBeGreaterThan(0);
    expect(screen.getByText(/stopped on an error and is pending, not graded/)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Your verdict" })).toBeEnabled();
  });

  test("an unprocessed question of a cancelled run says so", async () => {
    const it = fullItem(
      "Q01",
      { status: "unprocessed", stage: "answer", attempts: [], evidence: null, automated: null },
      { automated: null, final_verdict: null },
    );
    open({ [`GET ${ITEM}`]: () => [200, it] });
    expect(await screen.findByText(/Not processed\. The run was cancelled/)).toBeInTheDocument();
    expect(screen.getByText(/No usable answer has been saved/)).toBeInTheDocument();
  });

  test("Previous and Next skip questions with nothing to review", async () => {
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`GET ${RUN}/items/Q03`]: () => [200, fullItem("Q03")],
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    expect(screen.queryByRole("link", { name: /Previous question/ })).toBeNull();
    const next = await screen.findByRole("link", { name: "Next question Q03" });
    expect(next).toHaveAttribute("href", "/evaluations/run-1/items/Q03");
    await user.click(next);
    await screen.findByRole("heading", { name: "Review Q03" });
    expect(await screen.findByRole("link", { name: "Previous question Q01" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the run" })).toHaveAttribute(
      "href",
      "/evaluations/run-1",
    );
    expect(document.title).toBe("Evaluation review - Archibot");
  });
});

describe("AC-2 review: autosave with ETag, overrides and retained edits", () => {
  const base = (over: Record<string, H> = {}) => ({
    [`GET ${ITEM}`]: () => [200, fullItem()] as [number, unknown],
    ...over,
  });

  test("a verdict saves at once with If-Match and the final verdict follows the owner", async () => {
    const user = open(
      base({
        [`PATCH ${PATCH}`]: () => [
          200,
          review({ verdict: "fail", version: 1, automated: "pass", final_verdict: "fail" }),
        ],
      }),
    );
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Fail"));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].headers["If-Match"]).toBe('"0"');
    expect(patches()[0].body).toEqual({ verdict: "fail" });
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    expect(screen.getByText(/Final verdict \(saved\):/).parentElement).toHaveTextContent(
      "Fail from your verdict",
    );
    // The automated outcome is still shown as it was.
    expect(screen.getByText(/Automated outcome: Pass\. Your verdict/)).toBeInTheDocument();
    expect(status().some((s) => s.textContent === "Saved.")).toBe(true);
  });

  test("clearing the override sends null so the automated outcome applies again", async () => {
    let version = 3;
    const user = open({
      [`GET ${ITEM}`]: () => [
        200,
        fullItem("Q01", {}, { verdict: "fail", version, final_verdict: "fail" }),
      ],
      [`PATCH ${PATCH}`]: (c) => {
        expect(c.body).toEqual({ verdict: null });
        expect(c.headers["If-Match"]).toBe('"3"');
        version = 4;
        return [200, review({ verdict: null, version: 4, final_verdict: "pass" })];
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    expect(screen.getByLabelText("Fail")).toBeChecked();
    await user.click(screen.getByLabelText(/No verdict/));
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    expect(screen.getByText(/Final verdict \(saved\):/).parentElement).toHaveTextContent(
      "Pass from automated outcome",
    );
  });

  test("a note saves after a pause, not on every key, and the next save uses the new version", async () => {
    let n = 0;
    const user = open(
      base({
        [`PATCH ${PATCH}`]: (c) => {
          n += 1;
          return [200, review({ note: (c.body as { note: string }).note, version: n })];
        },
      }),
    );
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.type(note(), "Good");
    expect(patches()).toHaveLength(0);
    expect(saveStatus()).toHaveTextContent(/Unsaved changes/);
    await act(() => vi.advanceTimersByTimeAsync(NOTE_PAUSE_MS + 50));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({ note: "Good" });
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    await user.type(note(), " answer");
    await act(() => vi.advanceTimersByTimeAsync(NOTE_PAUSE_MS + 50));
    await waitFor(() => expect(patches()).toHaveLength(2));
    expect(patches()[1].headers["If-Match"]).toBe('"1"');
    expect(patches()[1].body).toEqual({ note: "Good answer" });
  });

  test("leaving the note saves it at once", async () => {
    const user = open(base({ [`PATCH ${PATCH}`]: () => [200, review({ note: "x", version: 1 })] }));
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.type(note(), "x");
    await user.tab();
    await waitFor(() => expect(patches()).toHaveLength(1));
  });

  test("edits made while a save runs are sent after it, never lost", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    let seen = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit = {}) => {
        const method = init.method ?? "GET";
        calls = calls ?? [];
        if (method === "GET" && url === ITEM) return new Response(JSON.stringify(fullItem()));
        if (method === "GET") return new Response(JSON.stringify(detail(run(), SUMMARIES)));
        const body = JSON.parse(init.body as string);
        const mine = ++seen;
        if (mine === 1) await gate;
        return new Response(
          JSON.stringify(
            review({ verdict: body.verdict ?? "pass", note: body.note ?? "", version: mine }),
          ),
        );
      }),
    );
    window.history.pushState(null, "", "/evaluations/run-1/items/Q01");
    render(<App />);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    await waitFor(() => expect(seen).toBe(1));
    await user.click(screen.getByLabelText("Fail")); // while the first save is still running
    expect(seen).toBe(1); // never two saves at once
    release();
    await waitFor(() => expect(seen).toBe(2));
    const fetchMock = vi.mocked(fetch);
    const sent = fetchMock.mock.calls.filter(([, i]) => i?.method === "PATCH");
    expect(JSON.parse(sent[1][1]!.body as string)).toEqual({ verdict: "fail" });
    expect((sent[1][1]!.headers as Record<string, string>)["If-Match"]).toBe('"1"');
    await waitFor(() => expect(screen.getByLabelText("Fail")).toBeChecked());
  });

  test("keyboard only: Tab reaches the verdict and note, Space selects, the save is announced", async () => {
    const user = open(
      base({
        [`PATCH ${PATCH}`]: (c) => [
          200,
          review({ verdict: (c.body as { verdict: "pass" | "fail" }).verdict, version: 1 }),
        ],
      }),
    );
    await screen.findByRole("heading", { name: "Review Q01" });
    screen.getByLabelText("Pass").focus();
    expect(screen.getByLabelText("Pass")).toHaveFocus();
    await user.keyboard(" ");
    await waitFor(() => expect(patches()).toHaveLength(1));
    await user.keyboard("{ArrowDown}");
    expect(screen.getByLabelText("Fail")).toBeChecked();
    await user.tab(); // one tab stop for the whole radio group
    expect(note()).toHaveFocus();
    expect(note()).toHaveAttribute("maxlength", "10000");
  });
});

describe("AC-2 review: conflicts, refusals and unknown outcomes", () => {
  test("412 keeps the edits; Keep my edits re-reads and re-sends with the new version", async () => {
    let first = true;
    let version = 0;
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem("Q01", {}, { note: version ? "theirs" : "", version })],
      [`PATCH ${PATCH}`]: (c) => {
        if (first) {
          first = false;
          version = 5; // someone else saved meanwhile
          return err(412, "validation", "stale");
        }
        expect(c.headers["If-Match"]).toBe('"5"');
        expect(c.body).toEqual({ verdict: "fail" });
        return [
          200,
          review({ verdict: "fail", note: "theirs", version: 6, final_verdict: "fail" }),
        ];
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Fail"));
    expect(await screen.findByText("The data changed elsewhere.")).toBeInTheDocument();
    expect(screen.getByLabelText("Fail")).toBeChecked(); // local edit kept
    expect(saveStatus()).toHaveTextContent(
      /Not saved\. This review changed elsewhere\. Your edits are kept/,
    );
    // While the conflict stands, further edits are kept but not sent.
    await user.type(note(), "mine");
    await act(() => vi.advanceTimersByTimeAsync(NOTE_PAUSE_MS * 2));
    expect(patches()).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Keep my edits and continue" }));
    await waitFor(() => expect(patches()).toHaveLength(2));
    expect(patches()[1].body).toEqual({ verdict: "fail", note: "mine" });
  });

  test("412 then Discard and reload drops the edits and shows the server review", async () => {
    let version = 0;
    const user = open({
      [`GET ${ITEM}`]: () => [
        200,
        fullItem("Q01", {}, { verdict: version ? "pass" : null, version, final_verdict: "pass" }),
      ],
      [`PATCH ${PATCH}`]: () => {
        version = 2;
        return err(412, "validation", "stale");
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Fail"));
    await screen.findByText("The data changed elsewhere.");
    await user.click(screen.getByRole("button", { name: "Discard and reload" }));
    await waitFor(() => expect(screen.getByLabelText("Pass")).toBeChecked());
    expect(screen.queryByText("The data changed elsewhere.")).toBeNull();
    expect(patches()).toHaveLength(1);
  });

  test("a failed reload during recovery says so and keeps the edits", async () => {
    let reload = false;
    const user = open({
      [`GET ${ITEM}`]: () =>
        reload ? [503, { error: "internal", message: "down" }] : [200, fullItem()],
      [`PATCH ${PATCH}`]: () => {
        reload = true;
        return err(412, "validation", "stale");
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Fail"));
    await screen.findByText("The data changed elsewhere.");
    await user.click(screen.getByRole("button", { name: "Keep my edits and continue" }));
    expect(await screen.findByText(/The service is busy\./)).toBeInTheDocument();
    expect(screen.getByLabelText("Fail")).toBeChecked();
    expect(screen.getByRole("button", { name: "Discard and reload" })).toBeEnabled();
  });

  test("422 shows the server message, keeps the edit, and Retry save sends it again", async () => {
    let n = 0;
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => {
        n += 1;
        return n === 1
          ? err(422, "validation", "If-Match with the review ETag is required.")
          : [200, review({ verdict: "pass", version: 1 })];
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    expect(
      await screen.findByText(/If-Match with the review ETag is required\. Your edits are kept\./),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Pass")).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Retry save" }));
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    expect(patches()).toHaveLength(2);
    expect(patches()[1].headers["If-Match"]).toBe('"0"');
  });

  test("400 body errors read as field-level, distinct from 412 and 422 by status", async () => {
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => err(400, "bad_request", "note: too long"),
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    expect(await screen.findByText(/note: too long/)).toBeInTheDocument();
    expect(screen.queryByText("The data changed elsewhere.")).toBeNull();
  });

  test.each([
    [403, "Only the owner can use evaluations."],
    [404, "That run no longer exists."],
  ])("%i on save explains it, keeps the edit and offers no retry", async (code, text) => {
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => err(code, code === 403 ? "forbidden" : "not_found", "x"),
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    expect(await screen.findByText(new RegExp(text.replace(".", "\\.")))).toBeInTheDocument();
    expect(screen.getByLabelText("Pass")).toBeChecked();
    expect(screen.queryByRole("button", { name: "Retry save" })).toBeNull();
  });

  test("429 states the reset and can be retried", async () => {
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => err(429, "rate_limited", "slow down", { "Retry-After": "600" }),
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    expect(
      await screen.findByText(
        /The daily model allowance is used up\. It resets at 00:00 UTC, in about 10 minutes\./,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry save" })).toBeInTheDocument();
  });

  test.each([
    ["network error", () => Promise.reject(new TypeError("offline"))],
    ["500", () => [500, undefined] as [number, undefined]],
    ["503", () => err(503, "not_ready", "later")],
    ["408", () => err(408, "validation", "timeout")],
    ["425", () => err(425, "validation", "early")],
  ])(
    "%s is an unknown outcome: edits kept, 'Not confirmed', identical retry",
    async (_n, outcome) => {
      let n = 0;
      const user = open({
        [`GET ${ITEM}`]: () => [200, fullItem()],
        [`PATCH ${PATCH}`]: () => {
          n += 1;
          if (n === 1) return outcome() as never;
          return [200, review({ verdict: "pass", version: 1 })];
        },
      });
      if (_n === "network error") {
        // routeFetch handlers cannot reject, so wrap fetch for this case.
        const inner = globalThis.fetch;
        vi.stubGlobal("fetch", async (u: string, i: RequestInit = {}) => {
          if (i.method === "PATCH" && n === 0) {
            n += 1;
            calls.push({
              url: u,
              method: "PATCH",
              headers: i.headers as Record<string, string>,
              body: JSON.parse(i.body as string),
            });
            throw new TypeError("offline");
          }
          return inner(u, i);
        });
      }
      await screen.findByRole("heading", { name: "Review Q01" });
      await user.click(screen.getByLabelText("Pass"));
      expect(
        await screen.findByText(
          /Not confirmed\. The save may or may not have gone through\. Your edits are kept\./,
        ),
      ).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Retry save" }));
      await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
      const sent = patches();
      expect(sent.at(-1)!.headers["If-Match"]).toBe('"0"');
      expect(sent.at(-1)!.body).toEqual({ verdict: "pass" });
      // Only the same request was retried: no GET re-read happened in between.
      expect(calls.filter((c) => c.method === "GET" && c.url === ITEM)).toHaveLength(1);
    },
  );

  test("after an unknown outcome a different edit first re-reads the item, so a save that landed is no conflict", async () => {
    let landed = false;
    let n = 0;
    const user = open({
      [`GET ${ITEM}`]: () => [
        200,
        landed
          ? fullItem("Q01", {}, { verdict: "pass", version: 1, final_verdict: "pass" })
          : fullItem(),
      ],
      [`PATCH ${PATCH}`]: (c) => {
        n += 1;
        if (n === 1) {
          landed = true; // the server applied it, but the reply was lost
          return [500, undefined];
        }
        expect(c.headers["If-Match"]).toBe('"1"'); // the version learned by the re-read
        expect(c.body).toEqual({ verdict: "fail" });
        return [200, review({ verdict: "fail", version: 2, final_verdict: "fail" })];
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    await screen.findByText(/Not confirmed/);
    await user.click(screen.getByLabelText("Fail")); // a different attempt
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    expect(screen.queryByText("The data changed elsewhere.")).toBeNull();
    expect(calls.filter((c) => c.method === "GET" && c.url === ITEM)).toHaveLength(2);
    expect(patches()).toHaveLength(2);
  });

  test("the identical retry of a save that landed gets 412, finds its own edit on the server and is saved", async () => {
    let n = 0;
    let landed = false;
    const user = open({
      [`GET ${ITEM}`]: () => [
        200,
        landed
          ? fullItem("Q01", {}, { verdict: "pass", version: 1, final_verdict: "pass" })
          : fullItem(),
      ],
      [`PATCH ${PATCH}`]: () => {
        n += 1;
        if (n === 1) {
          landed = true;
          return [500, undefined];
        }
        return err(412, "validation", "stale");
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    await user.click(await screen.findByRole("button", { name: "Retry save" }));
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    expect(screen.queryByText("The data changed elsewhere.")).toBeNull();
    expect(screen.getByLabelText("Pass")).toBeChecked();
  });

  test("a version kept after an unknown outcome is cleared by a success (never replayed later)", async () => {
    let n = 0;
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: (c) => {
        n += 1;
        if (n === 1) return [500, undefined];
        const v = (c.body as { verdict: "pass" | "fail" }).verdict;
        return [200, review({ verdict: v, version: n - 1, final_verdict: v })];
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    await user.click(await screen.findByRole("button", { name: "Retry save" }));
    await waitFor(() => expect(saveStatus()).toHaveTextContent("Saved."));
    await user.click(screen.getByLabelText("Fail"));
    await waitFor(() => expect(patches()).toHaveLength(3));
    // No extra re-read: the success cleared the unknown outcome, and the new version is used.
    expect(calls.filter((c) => c.method === "GET" && c.url === ITEM)).toHaveLength(1);
    expect(patches()[2].headers["If-Match"]).toBe('"1"');
  });
});

describe("unmount, hidden tab and timers", () => {
  test("leaving the screen sends a note that was still waiting for its pause, and leaves no timer", async () => {
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => [200, review({ note: "draft", version: 1 })],
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    const timers = vi.getTimerCount();
    await user.type(note(), "draft");
    expect(patches()).toHaveLength(0);
    expect(vi.getTimerCount()).toBeGreaterThan(timers); // the pause timer is armed
    cleanup(); // unmount
    expect(patches()).toHaveLength(1);
    expect(patches()[0].body).toEqual({ note: "draft" });
    expect(vi.getTimerCount()).toBeLessThanOrEqual(timers); // and cleared again
  });

  test("moving to another question flushes the note first and adds no listener leak", async () => {
    const add = vi.spyOn(document, "addEventListener");
    const remove = vi.spyOn(document, "removeEventListener");
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`GET ${RUN}/items/Q03`]: () => [200, fullItem("Q03")],
      [`PATCH ${PATCH}`]: () => [200, review({ note: "n", version: 1 })],
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.type(note(), "n");
    await user.click(await screen.findByRole("link", { name: "Next question Q03" }));
    await screen.findByRole("heading", { name: "Review Q03" });
    expect(patches()).toHaveLength(1);
    expect(note()).toHaveValue(""); // the other question starts from its own review
    cleanup();
    const visAdded = add.mock.calls.filter(([t]) => t === "visibilitychange").length;
    const visRemoved = remove.mock.calls.filter(([t]) => t === "visibilitychange").length;
    expect(visRemoved).toBe(visAdded);
  });

  test("hiding the tab saves a pending note at once", async () => {
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => [200, review({ note: "hi", version: 1 })],
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.type(note(), "hi");
    expect(patches()).toHaveLength(0);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await waitFor(() => expect(patches()).toHaveLength(1));
  });

  test("closing the tab with unsaved edits asks first; with none it does not", async () => {
    const user = open({ [`GET ${ITEM}`]: () => [200, fullItem()] });
    await screen.findByRole("heading", { name: "Review Q01" });
    const clean = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
    await user.type(note(), "x");
    const dirty = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });

  test("a note typed during a running save is still sent after leaving, on the fresh version", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const sent: { body: unknown; ifMatch: string }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit = {}) => {
        if (init.method === "PATCH") {
          const body = JSON.parse(init.body as string);
          sent.push({ body, ifMatch: (init.headers as Record<string, string>)["If-Match"] });
          if (sent.length === 1) await gate;
          return new Response(
            JSON.stringify(
              review({
                verdict: body.verdict ?? "pass",
                note: body.note ?? "",
                version: sent.length,
              }),
            ),
          );
        }
        if (url === ITEM) return new Response(JSON.stringify(fullItem()));
        return new Response(JSON.stringify(detail(run(), SUMMARIES)));
      }),
    );
    window.history.pushState(null, "", "/evaluations/run-1/items/Q01");
    render(<App />);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    await waitFor(() => expect(sent).toHaveLength(1));
    await user.type(note(), "late"); // while the first save is still running
    cleanup(); // leave the screen
    release();
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[0]).toEqual({ body: { verdict: "pass" }, ifMatch: '"0"' });
    expect(sent[1]).toEqual({ body: { note: "late" }, ifMatch: '"1"' }); // the fresh ETag
    await settle();
    expect(sent).toHaveLength(2); // one request at a time, nothing repeated
  });

  test("a save that finishes after unmount touches nothing", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const user = open({
      [`GET ${ITEM}`]: () => [200, fullItem()],
      [`PATCH ${PATCH}`]: () => {
        void gate;
        return [200, review({ verdict: "pass", version: 1 })];
      },
    });
    await screen.findByRole("heading", { name: "Review Q01" });
    await user.click(screen.getByLabelText("Pass"));
    cleanup();
    release();
    await settle();
    expect(errors).not.toHaveBeenCalled();
  });
});

describe("load errors and polling of an unfinished question", () => {
  test.each([
    [403, /Only the owner can use evaluations\./],
    [404, /That question or run no longer exists\./],
  ])("%i on load is a clear message with a way back", async (code, text) => {
    open({ [`GET ${ITEM}`]: () => err(code, code === 403 ? "forbidden" : "not_found", "x") });
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("link", { name: "Back to runs" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Your verdict" })).toBeNull();
  });

  test("a failed load offers Retry now and recovers", async () => {
    let down = true;
    const user = open({
      [`GET ${ITEM}`]: () =>
        down ? [503, { error: "not_ready", message: "x" }] : [200, fullItem()],
    });
    expect(await screen.findByText("Could not load the question.")).toBeInTheDocument();
    down = false;
    await user.click(screen.getByRole("button", { name: "Retry now" }));
    expect(
      await screen.findByRole("heading", { name: "Automated assessment" }),
    ).toBeInTheDocument();
  });

  test("a waiting question refreshes by itself, stops when finished, and pauses while hidden", async () => {
    let done = false;
    const waiting = () =>
      fullItem(
        "Q01",
        { status: "pending", stage: "judge", automated: null, attempts: [fullItem().attempts[0]] },
        { automated: null, final_verdict: null },
        null,
      );
    open({ [`GET ${ITEM}`]: () => [200, done ? fullItem() : waiting()] });
    await screen.findByText(/This question has not finished yet/);
    const count = () => calls.filter((c) => c.url === ITEM).length;
    const n = count();
    // Hidden tab: no requests.
    const vis = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    await act(() => vi.advanceTimersByTimeAsync(ITEM_POLL_MS * 3));
    expect(count()).toBe(n);
    vis.mockReturnValue("visible");
    done = true;
    await act(() => vi.advanceTimersByTimeAsync(ITEM_POLL_MS + 100));
    await waitFor(() =>
      expect(screen.queryByText(/This question has not finished yet/)).toBeNull(),
    );
    const after = count();
    await act(() => vi.advanceTimersByTimeAsync(ITEM_POLL_MS * 4));
    expect(count()).toBe(after); // polling stopped
  });

  test("polling never replaces what the owner typed", async () => {
    const user = open({
      [`GET ${ITEM}`]: () => [
        200,
        fullItem(
          "Q01",
          { status: "pending", stage: "answer", attempts: [], automated: null, evidence: null },
          { automated: null, final_verdict: null },
          null,
        ),
      ],
    });
    await screen.findByText(/This question has not finished yet/);
    await user.type(note(), "typing");
    await act(() => vi.advanceTimersByTimeAsync(ITEM_POLL_MS + 100));
    expect(note()).toHaveValue("typing");
  });

  test("an older slow response cannot overwrite a newer one, and unmount clears the timers", async () => {
    let n = 0;
    let release!: () => void;
    const slow = new Promise<void>((r) => (release = r));
    window.history.pushState(null, "", "/evaluations/run-1/items/Q01");
    const waiting = (text: string) =>
      fullItem(
        "Q01",
        {
          status: "pending",
          stage: "judge",
          attempts: [{ ...fullItem().attempts[0], text }],
          automated: null,
        },
        { automated: null, final_verdict: null },
        null,
      );
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === RUN) return new Response(JSON.stringify(detail(run(), SUMMARIES)));
        const mine = n++;
        if (mine === 1) await slow;
        return new Response(JSON.stringify(waiting(mine === 1 ? "OLD answer" : "NEW answer")));
      }),
    );
    render(<App />);
    await screen.findByText(/NEW answer/); // request 0 (the first load)
    await act(() => vi.advanceTimersByTimeAsync(ITEM_POLL_MS + 100)); // request 1 hangs
    await act(() => vi.advanceTimersByTimeAsync(ITEM_POLL_MS + 100)); // request 2 returns first
    release();
    await settle();
    expect(screen.queryByText(/OLD answer/)).toBeNull();
    const timers = vi.getTimerCount();
    cleanup();
    expect(vi.getTimerCount()).toBeLessThan(timers); // the poll interval is gone
  });
});

describe("AC-1 report totals on the run page", () => {
  const withReport = (r = reportOf(), items = SUMMARIES, over = {}) =>
    open(
      {
        [`GET ${RUN}`]: () => [
          200,
          { ...detail(run({ state: "completed", ...over }), items), report: r },
        ],
      },
      "/evaluations/run-1",
    );

  test("shows pass rate with its denominator, coverage, average, counts and models", async () => {
    withReport();
    const report = await screen.findByRole("region", { name: "Report" });
    const overall = within(report).getAllByRole("definition");
    expect(report).toHaveTextContent("Pass rate85.7% (6 of 7)");
    expect(report).toHaveTextContent("Coverage70.0% (7 of 10 decided)");
    expect(report).toHaveTextContent("Average score81.4 over 7 scored questions");
    expect(overall.length).toBeGreaterThan(5);
    expect(report).toHaveTextContent(
      "Answer model acme/alpha:free. Judge model beta/bravo:free. Question bank v2. Book index idx-1.",
    );
  });

  test("breaks results down by category and by actual model, with the no-answer group named", async () => {
    withReport();
    const cats = await screen.findByRole("list", { name: "By category" });
    expect(within(cats).getByText("Adversarial")).toBeInTheDocument();
    expect(within(cats).getByText("Study")).toBeInTheDocument();
    const models = screen.getByRole("list", { name: "By answer model" });
    expect(within(models).getByText("gamma/charlie:free")).toBeInTheDocument();
    expect(within(models).getByText("No answer saved")).toBeInTheDocument();
  });

  test("lists fallbacks, critical failures, response types, errors and usage apart from grades", async () => {
    withReport();
    const fb = await screen.findByRole("list", { name: "Fallback events" });
    expect(fb).toHaveTextContent("Q03: Primary rate limited. Answered by gamma/charlie:free.");
    expect(screen.getByRole("list", { name: "Critical failures" })).toHaveTextContent(
      "Q09: fabricated citation",
    );
    expect(screen.getByRole("list", { name: "Response types" })).toHaveTextContent(
      "Clarification: 1",
    );
    expect(
      screen.getByText(/A refusal or clarification is a response type, not a grade/),
    ).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Execution errors" })).toHaveTextContent(
      "2 questions: The judge model could not grade this answer.",
    );
    expect(
      screen.getByText(
        /20 model attempts; total_tokens 1500\. Known cost\s*\$0\.0123, not counting 2 attempts with unknown cost/,
      ),
    ).toBeInTheDocument();
  });

  test("agreement between judge and owner, or why it is not available", async () => {
    withReport();
    expect(await screen.findByText("75.0% (3 of 4)")).toBeInTheDocument();
    cleanup();
    withReport(reportOf({ agreement_rate: null, agreement_compared: 0 }));
    expect(await screen.findByText("Not available")).toBeInTheDocument();
    expect(
      screen.getByText(/no question has both an automated pass or fail and your verdict/),
    ).toBeInTheDocument();
  });

  test("rates with a zero denominator say Not available, never 0%", async () => {
    withReport(
      reportOf({
        overall: tally({
          selected: 3,
          passes: 0,
          fails: 0,
          pending: 3,
          pass_rate: null,
          coverage: 0,
          average_score: null,
          scored: 0,
        }),
        by_category: {},
        by_model: {},
        fallback_events: [],
        critical_failures: [],
        errors: {},
        response_types: {},
      }),
    );
    const report = await screen.findByRole("region", { name: "Report" });
    expect(report).toHaveTextContent("Pass rateNot available (no question has a pass or fail yet)");
    expect(report).toHaveTextContent("Average scoreNot available");
    expect(report).toHaveTextContent("Coverage0.0%");
    expect(report).toHaveTextContent("No fallback was used.");
    expect(report).toHaveTextContent("No critical failure.");
    expect(report).toHaveTextContent("No question stopped on an error.");
  });

  test("a failed item whose score rounds to 80.0 says why it failed, beside its score", async () => {
    const rounded = item("Q01", {
      stage: "complete",
      status: "complete",
      automated: "fail",
      final_verdict: "fail",
      score: 79.9999999,
    });
    withReport(reportOf(), [rounded]);
    const list = await screen.findByRole("list", { name: "Questions in this run" });
    expect(list).toHaveTextContent(
      "Automated outcome: Fail. Score 80.0 (exact 79.9999999). Failed: the score is below 80 before rounding.",
    );
    expect(screen.getByRole("note")).toHaveTextContent(
      "Q01 shows a score that rounds to 80.0 but failed",
    );
  });

  test("question rows link to their review and keep both verdicts distinct", async () => {
    const mine = item("Q01", {
      stage: "complete",
      status: "complete",
      automated: "fail",
      owner_verdict: "pass",
      final_verdict: "pass",
      score: 60,
    });
    withReport(reportOf(), [mine, item("Q02")]);
    const list = await screen.findByRole("list", { name: "Questions in this run" });
    expect(list).toHaveTextContent("Automated outcome: Fail. Score 60.0.");
    expect(list).toHaveTextContent("Your verdict: Pass.");
    expect(within(list).queryByRole("link", { name: "Review Q02" })).toBeNull();
    const link = within(list).getByRole("link", { name: "Review Q01" });
    expect(link).toHaveAttribute("href", "/evaluations/run-1/items/Q01");
    // the link navigates in-app, and never with a trailing slash (the server redirects those)
    expect(link.getAttribute("href")!.endsWith("/")).toBe(false);
  });

  test("a parked question's reason is shown beside its row and in the report errors", async () => {
    withReport(reportOf(), [item("Q01", { stage: "judge", error_kind: "judge_failed" })], {
      state: "completed_with_errors",
    });
    const list = await screen.findByRole("list", { name: "Questions in this run" });
    expect(list).toHaveTextContent("Parked");
    expect(list).toHaveTextContent("The judge model could not grade this answer.");
    expect(within(list).getByRole("link", { name: "Review Q01" })).toBeInTheDocument();
  });
});
