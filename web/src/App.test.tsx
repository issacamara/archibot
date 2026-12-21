import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "./App";
import type { AskResult } from "./api/client";

const CITE = {
  chapter: "Chapter 3: Data Governance",
  section: "Activities",
  page: "78",
  chunk_ids: ["c1", "c2"],
};
const CITE_LINE = 'DAMA-DMBOK2, Chapter 3: Data Governance, section "Activities", page 78';
const FULL: AskResult = {
  status: "answered_full",
  answer: "The council sets policy.",
  citations: [CITE],
};

type Reply = { status: number; body?: unknown };
let replies: Reply[];
let fetchMock: ReturnType<typeof vi.fn>;
const bodies = () => fetchMock.mock.calls.map(([, init]) => JSON.parse(init.body as string));

const json = (status: number, body?: unknown) =>
  new Response(body === undefined ? null : JSON.stringify(body), { status });

beforeEach(() => {
  replies = [];
  window.history.pushState(null, "", "/");
  fetchMock = vi.fn(async () => {
    const r = replies.shift();
    if (!r) throw new Error("unexpected fetch");
    return json(r.status, r.body);
  });
  // Owner-only model controls are absent for these tests (403); Ask works without them.
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    url === "/api/settings" || url === "/api/models"
      ? Promise.resolve(json(403, { error: "forbidden" }))
      : (fetchMock as unknown as typeof fetch)(url, init),
  );
});
afterEach(() => vi.unstubAllGlobals());

const reply = (status: number, body?: unknown) => replies.push({ status, body });
async function ask(text = "What is a council?") {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("Your question"), text);
  await user.click(screen.getByRole("button", { name: "Ask" }));
  return user;
}

describe("shell and idle state", () => {
  test("UX-001/002 empty state, purpose line, examples fill without submitting, no sign-in/share/export", async () => {
    render(<App />);
    expect(screen.getByRole("heading", { level: 1, name: "Ask the book" })).toBeInTheDocument();
    expect(screen.getByText("Nothing asked yet")).toBeInTheDocument();
    expect(screen.queryByText(/sign in|share|export|log ?out/i)).toBeNull();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Scenario: a fictional team Acme Ltd/ }));
    expect(screen.getByLabelText("Your scenario")).toHaveValue(
      "Scenario: a fictional team Acme Ltd has two customer lists with different IDs. What is a first step?",
    );
    expect(screen.getByRole("radio", { name: "Scenario" })).toBeChecked();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("Study/Scenario radiogroup and Form selector", async () => {
    render(<App />);
    const user = userEvent.setup();
    expect(screen.getByRole("radiogroup")).toBeInTheDocument();
    expect(screen.getByLabelText("Form")).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Scenario" }));
    expect(screen.queryByLabelText("Form")).toBeNull();
  });

  test("two routes via pushState, nav marks the current page", async () => {
    render(<App />);
    const user = userEvent.setup();
    expect(screen.getByRole("link", { name: "Ask" })).toHaveAttribute("aria-current", "page");
    await user.click(screen.getByRole("link", { name: "Saved answers" }));
    expect(window.location.pathname).toBe("/saved");
    expect(screen.getByRole("heading", { level: 1, name: "Saved answers" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Saved answers" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    act(() => window.history.back());
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 1, name: "Ask the book" })).toBeInTheDocument(),
    );
  });
});

describe("AC-1 each AskResult.status renders its state", () => {
  test("answered_full: answer, citation line, Save, request body", async () => {
    render(<App />);
    reply(200, FULL);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Form"), "reference");
    await user.type(screen.getByLabelText("Your question"), "What is a council?");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText("The council sets policy.")).toBeInTheDocument();
    expect(document.querySelector(".tag")).toHaveTextContent("Reference");
    expect(screen.getByText(CITE_LINE)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy citation" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save answer" })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(bodies()).toEqual([
      { mode: "study", form: "reference", question: "What is a council?" },
    ]);
  });

  test("answered_partial: supported, open, no-rule line, Not from the book block", async () => {
    render(<App />);
    reply(200, {
      status: "answered_partial",
      supported: "Assess first.",
      open: "Tool choice.",
      no_rule: true,
      not_from_book: "Consider a pilot.",
      citations: [CITE],
    });
    await ask();
    expect(
      await screen.findByRole("heading", { name: "What the book supports" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Assess first.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What the book leaves open" })).toBeInTheDocument();
    expect(screen.getByText("Tool choice.")).toBeInTheDocument();
    expect(screen.getByText("The book gives no sequence or rule for this.")).toBeInTheDocument();
    expect(screen.getByText("Not from the book")).toBeInTheDocument();
    expect(screen.getByText("Consider a pilot.")).toBeInTheDocument();
    expect(screen.getByText(CITE_LINE)).toBeInTheDocument();
  });

  test("answered_partial without no_rule omits the no-rule line", async () => {
    render(<App />);
    reply(200, { status: "answered_partial", supported: "A.", open: "B.", citations: [CITE] });
    await ask();
    await screen.findByText("A.");
    expect(screen.queryByText(/gives no sequence or rule/)).toBeNull();
  });

  test.each([
    ["out_of_scope", "Out of scope.", "This is not covered by the book, so no answer is given."],
    [
      "no_passage",
      "No passage found.",
      "No passage was found for this in the book. Try rephrasing.",
    ],
  ])("%s: notice only, no answer, citation or Save", async (status, strong, text) => {
    render(<App />);
    reply(200, { status, citations: [] });
    await ask();
    const notice = (await screen.findByText(strong)).closest("[role=status]")!;
    expect(notice.textContent).toContain(text);
    expect(screen.queryByText("Citation")).toBeNull();
    expect(screen.queryByRole("button", { name: /Save/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy citation" })).toBeNull();
  });
});

describe("AC-2 empty question", () => {
  test.each(["", "   \n "])(
    "blank %j: inline message, no request, focus returns to field",
    async (text) => {
      render(<App />);
      const user = userEvent.setup();
      const field = screen.getByLabelText("Your question");
      if (text) await user.type(field, text);
      await user.click(screen.getByRole("button", { name: "Ask" }));
      expect(screen.getByText("Enter a question")).toBeInTheDocument();
      expect(field).toHaveFocus();
      expect(field).toHaveAttribute("aria-invalid", "true");
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );
});

describe("AC-3 loading, busy, error", () => {
  test("loading: Ask disabled, aria-busy true, then released", async () => {
    render(<App />);
    let release!: (r: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((r) => (release = r)));
    await ask();
    const panel = document.getElementById("panel")!;
    expect(screen.getByRole("button", { name: "Ask" })).toHaveAttribute("aria-disabled", "true");
    expect(panel).toHaveAttribute("aria-busy", "true");
    expect(screen.getByText("Searching the book...")).toBeInTheDocument();
    expect(screen.getByLabelText("Your question")).toHaveValue("What is a council?");
    await act(async () => release(json(200, FULL)));
    expect(screen.getByRole("button", { name: "Ask" })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(panel).toHaveAttribute("aria-busy", "false");
  });

  test("busy (503): busy alert, Retry resubmits the kept question", async () => {
    render(<App />);
    reply(503, { error: "busy", message: "busy" });
    reply(200, FULL);
    const user = await ask();
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("The service is busy, try later.")).toBeInTheDocument();
    expect(alert).toHaveTextContent("Your question is kept.");
    expect(screen.getByLabelText("Your question")).toHaveValue("What is a council?");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("The council sets policy.")).toBeInTheDocument();
    expect(bodies()).toHaveLength(2);
    expect(bodies()[1]).toEqual(bodies()[0]);
  });

  test("500: error alert with Retry, focus on Retry", async () => {
    render(<App />);
    reply(500, { error: "x" });
    await ask();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Something went wrong. Your question is kept.");
    expect(screen.getByRole("button", { name: "Retry" })).toHaveFocus();
  });

  test("network failure shows the error alert", async () => {
    render(<App />);
    fetchMock.mockRejectedValueOnce(new TypeError("offline"));
    await ask();
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  });
});

describe("AC-4 one clarification; Save", () => {
  const clar: AskResult = {
    status: "clarify",
    clarification_question: "Which system holds the master record?",
  };

  test("Scenario: one clarification, then answer; a second clarify is not shown", async () => {
    render(<App />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "Scenario" }));
    await user.type(screen.getByLabelText("Your scenario"), "Two lists differ");
    reply(200, clar);
    await user.click(screen.getByRole("button", { name: "Ask" }));
    const reply1 = await screen.findByLabelText("Which system holds the master record?");
    expect(reply1).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Continue" })); // empty reply refused
    expect(screen.getByText("Enter a reply")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await user.type(reply1, "The CRM");
    reply(200, clar); // misbehaving server: second clarification
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByRole("alert");
    expect(screen.queryByLabelText("Which system holds the master record?")).toBeNull();
    expect(bodies()[1]).toEqual({
      mode: "scenario",
      question: "Two lists differ",
      clarification: { question: "Which system holds the master record?", reply: "The CRM" },
    });
    reply(200, { status: "answered_full", answer: "Start with the CRM.", citations: [CITE] });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Start with the CRM.")).toBeInTheDocument();
    expect(screen.queryByText("One question first")).toBeNull();
  });

  test("Save sends exactly question, answer, citation IDs; announces; button becomes Saved", async () => {
    render(<App />);
    reply(200, FULL);
    const user = await ask();
    await screen.findByText("The council sets policy.");
    reply(201, { id: "e1" });
    await user.click(screen.getByRole("button", { name: "Save answer" }));
    const saved = await screen.findByRole("button", { name: "Saved" });
    expect(saved).toHaveAttribute("aria-disabled", "true");
    expect(saved).toHaveFocus();
    expect(screen.getByText("Saved to Saved answers.").closest("[role=status]")).not.toBeNull();
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe("/api/entries");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({
      question: "What is a council?",
      answer: "The council sets policy.",
      citation_ids: ["c1", "c2"],
    });
  });

  test("Save failure shows an alert and keeps Save available", async () => {
    render(<App />);
    reply(200, FULL);
    const user = await ask();
    await screen.findByText("The council sets policy.");
    reply(500, { error: "x" });
    await user.click(screen.getByRole("button", { name: "Save answer" }));
    expect(await screen.findByText("Could not save. Try again.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save answer" })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });

  test("Copy citation writes the citation line to the clipboard", async () => {
    render(<App />);
    reply(200, FULL);
    const user = await ask();
    await screen.findByText("The council sets policy.");
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: write },
      configurable: true,
    });
    await user.click(screen.getByRole("button", { name: "Copy citation" }));
    expect(write).toHaveBeenCalledWith(CITE_LINE);
    expect(await screen.findByText("Citation copied.")).toBeInTheDocument();
  });
});

describe("AC-5 model text is text; no storage", () => {
  test("<script> renders as text and nothing is written to storage", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    render(<App />);
    const evil = '<script>window.__pwned=1</script><img src=x onerror="window.__pwned=1">';
    reply(200, {
      status: "answered_partial",
      supported: evil,
      open: evil,
      not_from_book: evil,
      citations: [{ ...CITE, section: evil }],
    });
    const user = await ask();
    expect(await screen.findAllByText(evil, { exact: false })).not.toHaveLength(0);
    const panel = document.getElementById("panel")!;
    expect(panel.querySelector("script, img")).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
    reply(201, { id: "e1" });
    await user.click(screen.getByRole("button", { name: "Save answer" }));
    await screen.findByRole("button", { name: "Saved" });
    await user.click(screen.getByRole("button", { name: "Dark theme" }));
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});

describe("#17 carry-over", () => {
  test("clarify reply input is limited to 1000 characters", async () => {
    render(<App />);
    reply(200, { status: "clarify", clarification_question: "Which team?" });
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "Scenario" }));
    await user.type(screen.getByLabelText("Your scenario"), "A scenario");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByLabelText("Which team?")).toHaveAttribute("maxlength", "1000");
  });

  test("focus stays on Ask while loading", async () => {
    render(<App />);
    reply(200, FULL);
    await ask();
    expect(screen.getByRole("button", { name: "Ask" })).toHaveFocus();
    await screen.findByText("The council sets policy.");
  });
});
