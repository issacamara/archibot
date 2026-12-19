import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "../App";
import { newestFirst } from "./SavedScreen";
import type { Entry } from "../api/client";

const CITE = { chapter: "Chapter 3", section: "Activities", page: "78", chunk_ids: ["c1"] };
const entry = (
  id: string,
  question: string,
  created_at: string,
  answer = `Answer ${id}`,
): Entry => ({
  id,
  question,
  answer,
  citation: [CITE],
  created_at,
  updated_at: created_at,
});
const OLD = entry("1", "Old question", "2026-01-01T10:00:00Z");
const MID = entry("2", "Mid question", "2026-02-01T10:00:00Z");
const NEW = entry("3", "New question", "2026-03-01T10:00:00Z");

type Reply = { status: number; body?: unknown };
let replies: Reply[];
let fetchMock: ReturnType<typeof vi.fn>;
const reply = (status: number, body?: unknown) => replies.push({ status, body });

beforeEach(() => {
  replies = [];
  window.history.pushState(null, "", "/saved");
  fetchMock = vi.fn(async () => {
    const r = replies.shift();
    if (!r) throw new Error("unexpected fetch");
    return new Response(r.body === undefined ? null : JSON.stringify(r.body), { status: r.status });
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

async function open(entries: Entry[]) {
  reply(200, entries);
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Saved answers" });
  if (entries.length) await screen.findAllByRole("article");
  return userEvent.setup();
}
const card = (q: string) => screen.getByRole("heading", { name: q }).closest("article")!;

describe("AC-1 list states (UX-015)", () => {
  test("empty list: message and link to Ask", async () => {
    const user = await open([]);
    expect(screen.getByText("No saved answers yet")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Go to Ask" }));
    expect(window.location.pathname).toBe("/");
  });

  test("one entry shows question, answer, citation, date, Edit and Delete", async () => {
    await open([NEW]);
    const c = within(card("New question"));
    expect(c.getByText("Answer 3")).toBeInTheDocument();
    expect(
      c.getByText('DAMA-DMBOK2, Chapter 3, section "Activities", page 78'),
    ).toBeInTheDocument();
    expect(c.getByText("Saved", { exact: false }).querySelector("time")).toHaveAttribute(
      "datetime",
      NEW.created_at,
    );
    expect(c.getByRole("button", { name: /Edit/ })).toBeInTheDocument();
    expect(c.getByRole("button", { name: /Delete/ })).toBeInTheDocument();
    expect(fetchMock.mock.calls[0][0]).toBe("/api/entries");
  });

  test("many entries render newest first whatever the server order", async () => {
    await open([OLD, NEW, MID]);
    const titles = screen.getAllByRole("article").map((a) => a.querySelector("h2")!.textContent);
    expect(titles).toEqual(["New question", "Mid question", "Old question"]);
  });

  test("loading state then error state with Retry", async () => {
    reply(500, { error: "x" });
    render(<App />);
    expect(screen.getByText("Loading saved answers...")).toBeInTheDocument();
    expect(await screen.findByText("Could not load saved answers.")).toBeInTheDocument();
    reply(200, [NEW]);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("New question")).toBeInTheDocument();
  });
});

describe("AC-2 inline edit (UX-016)", () => {
  test("Edit focuses the question; empty values refused with inline alert, no request", async () => {
    const user = await open([NEW]);
    await user.click(screen.getByRole("button", { name: /Edit/ }));
    const q = screen.getByLabelText("Question");
    expect(q).toHaveFocus();
    await user.clear(q);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Question and answer cannot be empty");
    expect(q).toHaveAttribute("aria-invalid", "true");
    expect(q).toHaveFocus();
    await user.type(q, "   ");
    await user.clear(screen.getByLabelText("Answer"));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("citation is read-only text, not a field", async () => {
    const user = await open([NEW]);
    await user.click(screen.getByRole("button", { name: /Edit/ }));
    expect(screen.getByText("Citation (read-only)")).toBeInTheDocument();
    expect(screen.getAllByRole("textbox")).toHaveLength(2);
  });

  test("Cancel restores stored text and returns focus to Edit", async () => {
    const user = await open([NEW]);
    await user.click(screen.getByRole("button", { name: /Edit/ }));
    await user.type(screen.getByLabelText("Question"), " changed");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("heading", { name: "New question" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Edit/ })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: /Edit/ }));
    expect(screen.getByLabelText("Question")).toHaveValue("New question");
  });

  test("Save changes sends PATCH with trimmed values, announces, refocuses Edit", async () => {
    const user = await open([NEW]);
    await user.click(screen.getByRole("button", { name: /Edit/ }));
    const q = screen.getByLabelText("Question");
    await user.clear(q);
    await user.type(q, "  Better question ");
    reply(200, { ...NEW, question: "Better question" });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("heading", { name: "Better question" })).toBeInTheDocument();
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe("/api/entries/3");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body)).toEqual({ question: "Better question", answer: "Answer 3" });
    expect(screen.getByText("Changes saved.").closest("[role=status]")).not.toBeNull();
    expect(screen.getByRole("button", { name: /Edit/ })).toHaveFocus();
  });

  test("server failure keeps the form and shows an alert", async () => {
    const user = await open([NEW]);
    await user.click(screen.getByRole("button", { name: /Edit/ }));
    reply(400, { error: "x" });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not save changes");
    expect(screen.getByLabelText("Question")).toBeInTheDocument();
  });
});

describe("AC-3 delete confirmation (UX-017)", () => {
  const openDialog = async () => {
    const user = await open([NEW, OLD]);
    const trigger = within(card("Old question")).getByRole("button", { name: /Delete/ });
    await user.click(trigger);
    return { user, trigger };
  };

  test("dialog states permanence, Cancel has initial focus", async () => {
    await openDialog();
    const dlg = screen.getByRole("dialog", { name: "Delete this entry permanently?" });
    expect(within(dlg).getByText("This cannot be undone.")).toBeInTheDocument();
    expect(within(dlg).getByRole("button", { name: "Cancel" })).toHaveFocus();
  });

  test("Cancel closes, sends nothing, focus returns to the trigger", async () => {
    const { user, trigger } = await openDialog();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("Escape (native cancel then close) closes and returns focus", async () => {
    const { trigger } = await openDialog();
    const dlg = screen.getByRole("dialog") as HTMLDialogElement;
    dlg.close(); // native Escape closes the dialog, then fires "close"
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(trigger).toHaveFocus();
  });

  test("confirm sends DELETE, removes the item, announces, moves focus to heading", async () => {
    const { user } = await openDialog();
    reply(204);
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByText("Old question")).toBeNull());
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe("/api/entries/1");
    expect(init.method).toBe("DELETE");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("Entry deleted. 1 entry remain in Saved answers.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("heading", { level: 1 })).toHaveFocus());
    expect(screen.queryByRole("button", { name: /undo/i })).toBeNull();
  });

  test("D2 a failed delete alert does not reappear when a dialog is reopened", async () => {
    const { user } = await openDialog();
    reply(500, { error: "x" });
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await screen.findByText("Could not delete. Try again.");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(within(card("New question")).getByRole("button", { name: /Delete/ }));
    expect(screen.queryByText("Could not delete. Try again.")).toBeNull();
  });

  test("D3 DELETE 404 counts as already deleted", async () => {
    const { user } = await openDialog();
    reply(404, { error: "not_found" });
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByText("Old question")).toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText(/Entry deleted\. 1 entry remain/)).toBeInTheDocument();
  });

  test("D4 PATCH 404 removes the entry and says it no longer exists", async () => {
    const user = await open([NEW, OLD]);
    await user.click(within(card("Old question")).getByRole("button", { name: /Edit/ }));
    reply(404, { error: "not_found" });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByText("Old question")).toBeNull());
    expect(screen.getByText("This answer no longer exists.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
  });

  test("D4 edit in flight, another entry deleted: the PATCH result does not resurrect it", async () => {
    const user = await open([NEW, OLD]);
    await user.click(within(card("Old question")).getByRole("button", { name: /Edit/ }));
    const q = screen.getByLabelText("Question");
    await user.type(q, " v2");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    fetchMock.mockImplementationOnce(async () => {
      await gate;
      return new Response(JSON.stringify({ ...OLD, question: "Old question v2" }), { status: 200 });
    });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await user.click(within(card("New question")).getByRole("button", { name: /Delete/ }));
    reply(204);
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByText("New question")).toBeNull());
    release();
    expect(await screen.findByRole("heading", { name: "Old question v2" })).toBeInTheDocument();
    expect(screen.queryByText("New question")).toBeNull();
    expect(screen.getAllByRole("article")).toHaveLength(1);
  });

  test("deleting the last entry shows the empty state and focuses the heading", async () => {
    const user = await open([NEW]);
    await user.click(screen.getByRole("button", { name: /Delete/ }));
    reply(204);
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("No saved answers yet")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("heading", { level: 1 })).toHaveFocus());
  });

  test("failed delete keeps the item and the dialog with an alert", async () => {
    const { user } = await openDialog();
    reply(500, { error: "x" });
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Could not delete. Try again.")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("Old question")).toBeInTheDocument();
  });
});

describe("AC-4 markup renders as text", () => {
  test("script and img in question, answer and citation stay inert text", async () => {
    const evil = '<script>window.__pwned=1</script><img src=x onerror="window.__pwned=1">';
    const e = {
      ...entry("9", evil, "2026-04-01T00:00:00Z", evil),
      citation: [{ ...CITE, section: evil }],
    };
    await open([e]);
    expect(screen.getAllByText(evil, { exact: false }).length).toBeGreaterThan(1);
    expect(document.querySelector("main script, main img")).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });
});

describe("D6 newest first compares instants", () => {
  const at = (id: string, created_at: string) => entry(id, id, created_at);
  test("mixed offsets and fractional seconds, ties stable, invalid last", () => {
    const list = [
      at("bad", "not a date"),
      at("a", "2026-03-01T10:00:00Z"),
      at("b", "2026-03-01T12:00:00+03:00"), // 09:00Z, older than a
      at("c", "2026-03-01T10:00:00.500Z"), // newer than a
      at("tie1", "2026-01-01T00:00:00Z"),
      at("tie2", "2026-01-01T00:00:00Z"),
    ];
    expect(list.sort(newestFirst).map((e) => e.id)).toEqual(["c", "a", "b", "tie1", "tie2", "bad"]);
  });
});
