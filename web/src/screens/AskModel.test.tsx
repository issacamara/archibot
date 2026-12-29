import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "../App";
import {
  ALL,
  FREE_A,
  FREE_B,
  FREE_C,
  GONE,
  PAID,
  SETTINGS,
  routeFetch,
  type Call,
} from "./modelFixtures";

const CATALOG = { refreshed_at: "2026-12-20T10:00:00Z", models: ALL };
const CITE = { chapter: "Ch 3", section: "Act", page: "78", chunk_ids: ["c1"] };
let calls: Call[];
let askReply: () => [number, unknown?, Record<string, string>?];
let settings: object;

beforeEach(() => {
  window.history.pushState(null, "", "/");
  settings = SETTINGS;
  askReply = () => [200, { status: "answered_full", answer: "Policy.", citations: [CITE] }];
  calls = routeFetch({
    "GET /api/settings": () => [200, settings],
    "GET /api/models": () => [200, CATALOG],
    "POST /api/ask": () => askReply(),
  });
});
afterEach(() => vi.unstubAllGlobals());

async function ready() {
  render(<App />);
  await screen.findByLabelText("Answer model");
  return userEvent.setup();
}
async function ask(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("Your question"), "What is a council?");
  await user.click(screen.getByRole("button", { name: "Ask" }));
}
const sent = () => calls.find((c) => c.url === "/api/ask")!.body;

describe("Ask model control", () => {
  test("defaults to the saved answer model and sends it", async () => {
    const user = await ready();
    expect(screen.getByLabelText("Answer model")).toHaveValue(FREE_A.id);
    await ask(user);
    await screen.findByText("Policy.");
    expect(sent()).toMatchObject({ mode: "study", answer_model: FREE_A.id });
  });

  test("a per-question choice overrides the default; favorites are grouped first", async () => {
    const user = await ready();
    const select = screen.getByLabelText("Answer model");
    expect(select.querySelector("optgroup")).toHaveAttribute("label", "Favorites");
    await user.selectOptions(select, FREE_C.id);
    await ask(user);
    await screen.findByText("Policy.");
    expect(sent()).toMatchObject({ answer_model: FREE_C.id });
  });

  test("automatic omits answer_model", async () => {
    const user = await ready();
    await user.selectOptions(screen.getByLabelText("Answer model"), "");
    await ask(user);
    await screen.findByText("Policy.");
    expect(sent()).not.toHaveProperty("answer_model");
  });

  test.each([false, true])("lists free models only (paid opt-in %s)", async (optIn) => {
    settings = { ...SETTINGS, paid_opt_in: optIn };
    await ready();
    const select = screen.getByLabelText("Answer model");
    expect(within(select).queryByRole("option", { name: /delta-pro|retired/ })).toBeNull();
    expect(within(select).getByRole("option", { name: /alpha/ })).toBeEnabled();
  });

  test("a saved paid model stays listed and is sent after opt-in", async () => {
    settings = { ...SETTINGS, paid_opt_in: true, answer_model: PAID.id };
    const user = await ready();
    expect(screen.getByLabelText("Answer model")).toHaveValue(PAID.id);
    await ask(user);
    await screen.findByText("Policy.");
    expect(sent()).toMatchObject({ answer_model: PAID.id });
  });

  test("an unavailable saved default falls back to automatic with a note", async () => {
    settings = { ...SETTINGS, answer_model: GONE.id };
    const user = await ready();
    expect(screen.getByLabelText("Answer model")).toHaveValue("");
    expect(
      screen.getByText(/is unavailable, so the automatic free models are used/),
    ).toBeInTheDocument();
    await ask(user);
    await screen.findByText("Policy.");
    expect(sent()).not.toHaveProperty("answer_model");
  });

  test("control is hidden when settings are not available (not the owner)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response('{"error":"forbidden"}', { status: 403 })),
    );
    render(<App />);
    await screen.findByLabelText("Your question");
    expect(screen.queryByLabelText("Answer model")).toBeNull();
  });
});

describe("Ask result model evidence and failures", () => {
  test("used as requested", async () => {
    askReply = () => [
      200,
      {
        status: "answered_full",
        answer: "Policy.",
        citations: [CITE],
        requested_model: FREE_A.id,
        actual_model: FREE_A.id,
      },
    ];
    const user = await ready();
    await ask(user);
    expect(await screen.findByText(`Answered by ${FREE_A.id}.`)).toBeInTheDocument();
  });

  test("fallback shows requested, actual and a plain reason", async () => {
    askReply = () => [
      200,
      {
        status: "answered_full",
        answer: "Policy.",
        citations: [CITE],
        requested_model: FREE_A.id,
        actual_model: FREE_B.id,
        fallback_reason: "rate",
      },
    ];
    const user = await ready();
    await ask(user);
    const note = await screen.findByTestId("model-line");
    expect(note).toHaveTextContent(
      `Fallback used. Answered by ${FREE_B.id} instead of ${FREE_A.id} because it hit a rate limit.`,
    );
  });

  test("429 shows the reset time from Retry-After and no Retry button", async () => {
    askReply = () => [429, { error: "daily_limit", message: "x" }, { "Retry-After": "18000" }];
    const user = await ready();
    await ask(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "resets at 00:00 UTC, in about 5 hours",
    );
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  test("422 for the chosen model asks for another model", async () => {
    askReply = () => [422, { error: "validation", message: "model" }];
    const user = await ready();
    await ask(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That model cannot be used right now",
    );
    expect(screen.getByLabelText("Your question")).toHaveValue("What is a council?");
  });

  test("busy 503 still offers Retry", async () => {
    askReply = () => [503, { error: "busy", message: "x" }, { "Retry-After": "30" }];
    const user = await ready();
    await ask(user);
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
