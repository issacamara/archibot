import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "../App";
import { ALL, FREE_A, FREE_C, GONE, PAID, SETTINGS, routeFetch, type Call } from "./modelFixtures";

const CATALOG = { refreshed_at: "2026-12-20T10:00:00Z", models: ALL };
let calls: Call[];
let put: (c: Call) => [number, unknown?, Record<string, string>?];
let settings: () => [number, unknown?];

beforeEach(() => {
  window.history.pushState(null, "", "/settings");
  put = (c) => [200, { ...(c.body as object), version: 4 }];
  settings = () => [200, SETTINGS];
  calls = routeFetch({
    "GET /api/settings": () => settings(),
    "GET /api/models": () => [200, CATALOG],
    "PUT /api/settings": (c) => put(c),
    "POST /api/models/refresh": () => [
      200,
      {
        ...CATALOG,
        refreshed_at: "2026-12-21T09:00:00Z",
        models: [...ALL, { ...FREE_A, id: "new/one:free", name: "one", new: true }],
      },
    ],
  });
});
afterEach(() => vi.unstubAllGlobals());

async function open() {
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Settings" });
  await screen.findByRole("list", { name: "Models" });
  return userEvent.setup();
}
const row = (name: string) => screen.getByText(name, { selector: "strong" }).closest("li")!;
const save = (user: ReturnType<typeof userEvent.setup>) =>
  user.click(screen.getByRole("button", { name: "Save settings" }));

describe("AC-1 models, favorites, pricing, filters, search", () => {
  test("lists models with price, context, free/paid, unavailable, and favorites first", async () => {
    await open();
    const names = within(screen.getByRole("list", { name: "Models" }))
      .getAllByRole("listitem")
      .map((li) => li.querySelector("strong")!.textContent);
    expect(names[0]).toBe("charlie");
    expect(within(row("delta-pro")).getByText("Paid")).toBeInTheDocument();
    expect(
      within(row("delta-pro")).getByText(/\$2\.5 in \/ \$10 out per 1M tokens/),
    ).toBeInTheDocument();
    expect(within(row("alpha")).getByText(/Free/, { selector: ".hint" })).toBeInTheDocument();
    expect(within(row("alpha")).getByText(/32,000 tokens/)).toBeInTheDocument();
    expect(
      within(row("retired")).getByText("Unavailable", { selector: ".tag" }),
    ).toBeInTheDocument();
  });

  test("search by provider or model and the free/paid filters", async () => {
    const user = await open();
    await user.type(screen.getByLabelText("Search by provider or model"), "DELTA");
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    await user.clear(screen.getByLabelText("Search by provider or model"));
    await user.click(screen.getByRole("radio", { name: "Paid" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    await user.click(screen.getByRole("radio", { name: "Free" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(4);
    await user.type(screen.getByLabelText("Search by provider or model"), "zzz");
    expect(screen.getByText("No models match.")).toBeInTheDocument();
  });

  test("favorite toggles and is saved with the settings", async () => {
    const user = await open();
    await user.click(within(row("alpha")).getByRole("checkbox", { name: /Favorite/ }));
    await save(user);
    await screen.findByText(/Saved\. Other devices/);
    const sent = calls.find((c) => c.method === "PUT")!;
    expect((sent.body as { favorites: string[] }).favorites).toEqual([FREE_C.id, FREE_A.id]);
    expect(sent.headers["If-Match"]).toBe('"3"');
  });
});

describe("BR-024 dropdowns list free models only", () => {
  test("no paid or retired option, even with paid models allowed", async () => {
    const user = await open();
    await user.click(screen.getByRole("checkbox", { name: "Allow paid models" }));
    for (const label of ["Default answer model", "Default judge model"]) {
      const select = within(screen.getByLabelText(label));
      expect(select.queryByRole("option", { name: /delta-pro|retired/ })).toBeNull();
      expect(select.getByRole("option", { name: /alpha/ })).toBeEnabled();
    }
  });

  test("a paid model chosen from its card stays the dropdown value", async () => {
    const user = await open();
    await user.click(screen.getByRole("checkbox", { name: "Allow paid models" }));
    await user.click(screen.getByRole("button", { name: /Use as answer model, delta-pro/ }));
    expect(screen.getByLabelText("Default answer model")).toHaveValue(PAID.id);
  });
});

describe("AC-1 paid opt-in is explicit", () => {
  test("paid models cannot be chosen until the opt-in is on", async () => {
    const user = await open();
    const use = () => within(row("delta-pro")).getByRole("button", { name: /answer model/ });
    expect(use()).toHaveAttribute("aria-disabled", "true");
    expect(use()).toHaveAccessibleName(/Needs paid opt-in/);
    await user.click(use());
    expect(use()).toHaveAttribute("aria-pressed", "false");
    await user.click(screen.getByRole("checkbox", { name: "Allow paid models" }));
    await user.click(use());
    expect(use()).toHaveAttribute("aria-pressed", "true");
    await save(user);
    await screen.findByText(/Saved\. Other devices/);
    const body = calls.find((c) => c.method === "PUT")!.body as typeof SETTINGS;
    expect(body).toMatchObject({ answer_model: PAID.id, paid_opt_in: true });
    expect("version" in body).toBe(false);
  });

  test("a paid default without opt-in is not sent", async () => {
    const user = await open();
    await user.click(screen.getByRole("checkbox", { name: "Allow paid models" }));
    await user.click(within(row("delta-pro")).getByRole("button", { name: /Use as answer/ }));
    await user.click(screen.getByRole("checkbox", { name: "Allow paid models" }));
    await save(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(/paid/);
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });
});

describe("AC-1 separate defaults", () => {
  test("answer and judge are separate and must differ", async () => {
    const user = await open();
    await user.selectOptions(screen.getByLabelText("Default judge model"), FREE_A.id);
    await save(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("must differ");
    await user.selectOptions(screen.getByLabelText("Default judge model"), FREE_C.id);
    await save(user);
    await screen.findByText(/Saved\. Other devices/);
    expect(calls.find((c) => c.method === "PUT")!.body).toMatchObject({
      answer_model: FREE_A.id,
      judge_model: FREE_C.id,
    });
  });

  test("free fallbacks are limited to available free models", async () => {
    await open();
    expect(
      within(row("delta-pro")).getByRole("checkbox", { name: /Free fallback/ }),
    ).toBeDisabled();
    expect(within(row("retired")).getByRole("checkbox", { name: /Free fallback/ })).toBeDisabled();
    expect(within(row("bravo")).getByRole("checkbox", { name: /Free fallback/ })).toBeChecked();
  });
});

describe("AC-1 manual refresh", () => {
  test("refresh posts, shows the new time and the new model", async () => {
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Refresh model list" }));
    expect(await screen.findByText(/Model list refreshed/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/models/refresh")).toBe(true);
    expect(within(row("one")).getByText("New")).toBeInTheDocument();
  });

  test("a failed refresh keeps the list and says so", async () => {
    const user = await open();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "not_ready" }), { status: 503 })),
    );
    await user.click(screen.getByRole("button", { name: "Refresh model list" }));
    expect(await screen.findByText(/Refresh failed/)).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").length).toBeGreaterThan(0);
  });
});

describe("AC-2 persistence, unavailable choices and conflicts", () => {
  test("saved choices load on another device", async () => {
    settings = () => [
      200,
      { ...SETTINGS, answer_model: FREE_C.id, favorites: [FREE_A.id], version: 9 },
    ];
    await open();
    expect(screen.getByLabelText("Default answer model")).toHaveValue(FREE_C.id);
    expect(within(row("alpha")).getByRole("checkbox", { name: /Favorite/ })).toBeChecked();
  });

  test("an unavailable saved default is flagged and cannot be saved", async () => {
    settings = () => [200, { ...SETTINGS, answer_model: GONE.id }];
    const user = await open();
    expect(screen.getByLabelText("Default answer model")).toHaveValue(GONE.id);
    expect(screen.getByText(/This model is unavailable/)).toBeInTheDocument();
    await save(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(/not available/);
  });

  test("412 keeps local edits; Keep my edits retries with the new version", async () => {
    let n = 0;
    put = () =>
      ++n === 1
        ? [412, { error: "validation", message: "stale" }]
        : [200, { ...SETTINGS, version: 8 }];
    const user = await open();
    await user.click(within(row("alpha")).getByRole("checkbox", { name: /Favorite/ }));
    await save(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(/changed on another device/);
    expect(within(row("alpha")).getByRole("checkbox", { name: /Favorite/ })).toBeChecked();
    settings = () => [200, { ...SETTINGS, version: 7 }];
    await user.click(screen.getByRole("button", { name: "Keep my edits and continue" }));
    await save(user);
    await screen.findByText(/Saved\. Other devices/);
    const puts = calls.filter((c) => c.method === "PUT");
    expect(puts.map((c) => c.headers["If-Match"])).toEqual(['"3"', '"7"']);
    expect((puts[1].body as { favorites: string[] }).favorites).toContain(FREE_A.id);
  });

  test("422 shows the server message and keeps edits", async () => {
    put = () => [422, { error: "validation", message: "Invalid settings: bad id" }];
    const user = await open();
    await user.click(within(row("alpha")).getByRole("checkbox", { name: /Favorite/ }));
    await save(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid settings: bad id");
    expect(within(row("alpha")).getByRole("checkbox", { name: /Favorite/ })).toBeChecked();
  });

  test("load failure shows Retry", async () => {
    settings = () => [403, { error: "forbidden" }];
    render(<App />);
    expect(await screen.findByText("Settings could not be loaded.")).toBeInTheDocument();
    settings = () => [200, SETTINGS];
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByRole("list", { name: "Models" });
  });
});

describe("AC-2 keyboard and mobile", () => {
  test("every control is reachable by Tab and operable by keyboard", async () => {
    const user = await open();
    const fav = within(row("alpha")).getByRole("checkbox", { name: /Favorite/ });
    fav.focus();
    await user.keyboard(" ");
    expect(fav).toBeChecked();
    await user.tab();
    expect(within(row("alpha")).getByRole("checkbox", { name: /Free fallback/ })).toHaveFocus();
    await user.tab();
    expect(within(row("alpha")).getByRole("button", { name: /Selected as answer/ })).toHaveFocus();
    const judge = within(row("charlie")).getByRole("button", { name: /Use as judge/ });
    judge.focus();
    await user.keyboard("{Enter}");
    expect(judge).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
  });

  test("controls are labelled for assistive technology", async () => {
    await open();
    for (const l of [
      "Default answer model",
      "Default judge model",
      "Allow paid models",
      "Search by provider or model",
    ])
      expect(screen.getByLabelText(l)).toBeInTheDocument();
    expect(screen.getByRole("radiogroup")).toBeInTheDocument();
  });
});
