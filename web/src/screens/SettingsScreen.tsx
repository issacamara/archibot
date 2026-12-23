import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  getSettings,
  listModels,
  refreshModels,
  saveSettings,
  type ModelCatalog,
  type ModelInfo,
  type Settings,
} from "../api/client";
import { IconCheck, IconInfo, IconWarn } from "../layout/icons";
import { contextText, inDropdown, matches, modelLabel, priceText } from "./models";

type Filter = "all" | "free" | "paid";
type Status =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "saved" }
  | { kind: "stale" }
  | { kind: "invalid"; message: string }
  | { kind: "failed" };

const SHOW_LIMIT = 50;

const when = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
};

type Prefs = Omit<Settings, "version">;
const prefsOf = (s: Settings): Prefs => ({
  answer_model: s.answer_model,
  judge_model: s.judge_model,
  favorites: s.favorites,
  free_fallbacks: s.free_fallbacks,
  paid_opt_in: s.paid_opt_in,
  question_ids: s.question_ids,
});

export function SettingsScreen() {
  const [loaded, setLoaded] = useState<"loading" | "error" | "ready">("loading");
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [version, setVersion] = useState(0);
  const [prefs, setPrefs] = useState<Prefs | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [status, setStatus] = useState<Status>({ kind: "idle" });
  const [refresh, setRefresh] = useState<"idle" | "busy" | "ok" | "failed">("idle");
  const [problem, setProblem] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  const [reloads, setReloads] = useState(0);
  useEffect(() => {
    let live = true;
    Promise.all([getSettings(), listModels()])
      .then(([s, c]) => {
        if (!live) return;
        setVersion(s.version);
        setPrefs(prefsOf(s));
        setCatalog(c);
        setLoaded("ready");
        setStatus({ kind: "idle" });
      })
      .catch(() => live && setLoaded("error"));
    return () => {
      live = false;
    };
  }, [reloads]);
  const reload = () => {
    setLoaded("loading");
    setReloads((n) => n + 1);
  };

  const models = useMemo(() => catalog?.models ?? [], [catalog]);
  const byId = useMemo(() => new Map(models.map((m) => [m.id, m])), [models]);

  const shown = useMemo(
    () =>
      models
        .filter((m) => matches(m, query))
        .filter((m) => (filter === "all" ? true : filter === "free" ? m.free : !m.free))
        .sort(
          (a, b) =>
            Number(prefs?.favorites.includes(b.id)) - Number(prefs?.favorites.includes(a.id)) ||
            a.provider.localeCompare(b.provider) ||
            a.name.localeCompare(b.name),
        ),
    [models, query, filter, prefs?.favorites],
  );

  if (loaded === "loading")
    return (
      <>
        <h1 ref={heading}>Settings</h1>
        <p className="load-label" role="status">
          Loading settings...
        </p>
      </>
    );
  if (loaded === "error" || !prefs || !catalog)
    return (
      <>
        <h1>Settings</h1>
        <div className="notice err" role="alert">
          <IconWarn />
          <div>
            <strong>Settings could not be loaded.</strong> Model choices are not available right
            now.
            <div className="row">
              <button type="button" className="primary" onClick={reload}>
                Retry
              </button>
            </div>
          </div>
        </div>
      </>
    );

  const update = (patch: Partial<Prefs>) => {
    setPrefs({ ...prefs, ...patch });
    setProblem("");
    if (status.kind !== "stale") setStatus({ kind: "idle" });
  };
  const toggle = (list: string[], id: string) =>
    list.includes(id) ? list.filter((x) => x !== id) : [...list, id];

  // A model can be chosen when OpenRouter still lists it, and a paid one only with opt-in.
  const choosable = (m: ModelInfo, role: "answer" | "judge") =>
    m.available && m.roles.includes(role) && (m.free || prefs.paid_opt_in);
  const why = (m: ModelInfo, role: "answer" | "judge") =>
    !m.available
      ? "Unavailable"
      : !m.roles.includes(role)
        ? `Not ${role}-compatible`
        : !m.free && !prefs.paid_opt_in
          ? "Needs paid opt-in"
          : "";

  const picked = (id: string) => byId.get(id);
  const unavailablePick = (id: string, role: "answer" | "judge") => {
    const m = picked(id);
    return !m || !m.available || !m.roles.includes(role);
  };

  async function save() {
    if (!prefs) return;
    const err = validate();
    if (err) {
      setProblem(err);
      return;
    }
    setStatus({ kind: "saving" });
    try {
      const next = await saveSettings(prefs, version);
      setVersion(next.version);
      setPrefs(prefsOf(next));
      setStatus({ kind: "saved" });
    } catch (e) {
      if (e instanceof ApiError && e.status === 412) setStatus({ kind: "stale" });
      else if (e instanceof ApiError && e.status === 422)
        setStatus({ kind: "invalid", message: e.message });
      else setStatus({ kind: "failed" });
    }
  }

  function validate(): string {
    if (!prefs) return "";
    if (prefs.answer_model === prefs.judge_model) return "Answer and judge models must differ.";
    for (const [role, id] of [
      ["answer", prefs.answer_model],
      ["judge", prefs.judge_model],
    ] as const) {
      const m = picked(id);
      if (!m || !m.available) return `The ${role} model is not available. Choose another.`;
      if (!m.roles.includes(role)) return `The ${role} model cannot fill that role.`;
      if (!m.free && !prefs.paid_opt_in)
        return `The ${role} model is paid. Turn on paid models or choose a free one.`;
    }
    return "";
  }

  /** Keep local edits, adopt the server version so the next save can succeed. */
  async function reapply() {
    try {
      const s = await getSettings();
      setVersion(s.version);
      setStatus({ kind: "idle" });
    } catch {
      setStatus({ kind: "failed" });
    }
  }

  async function doRefresh() {
    setRefresh("busy");
    try {
      setCatalog(await refreshModels());
      setRefresh("ok");
    } catch {
      setRefresh("failed");
    }
  }

  const rows = shown.slice(0, SHOW_LIMIT);

  return (
    <>
      <h1 ref={heading}>Settings</h1>
      <p className="lead">
        Choose the models used for Ask and for evaluation. Choices are saved to your account and
        follow you to every device.
      </p>

      <section className="card" aria-labelledby="defaults">
        <h2 id="defaults">Defaults</h2>
        <div className="grid2">
          <div>
            <label htmlFor="ans">Default answer model</label>
            <select
              id="ans"
              value={prefs.answer_model}
              aria-describedby={
                unavailablePick(prefs.answer_model, "answer") ? "ans-note" : undefined
              }
              onChange={(e) => update({ answer_model: e.target.value })}
            >
              <ModelOptions
                models={models}
                current={prefs.answer_model}
                kind="answer"
                choosable={choosable}
                why={why}
                favorites={prefs.favorites}
              />
            </select>
            {unavailablePick(prefs.answer_model, "answer") && (
              <p id="ans-note" className="field-err">
                This model is unavailable. Ask uses your free fallbacks until you choose another.
              </p>
            )}
          </div>
          <div>
            <label htmlFor="jdg">Default judge model</label>
            <select
              id="jdg"
              value={prefs.judge_model}
              aria-describedby={
                unavailablePick(prefs.judge_model, "judge") ? "jdg-note" : undefined
              }
              onChange={(e) => update({ judge_model: e.target.value })}
            >
              <ModelOptions
                models={models}
                current={prefs.judge_model}
                kind="judge"
                choosable={choosable}
                why={why}
                favorites={prefs.favorites}
              />
            </select>
            {unavailablePick(prefs.judge_model, "judge") && (
              <p id="jdg-note" className="field-err">
                This model is unavailable. Choose another judge before running an evaluation.
              </p>
            )}
          </div>
        </div>
        <p className="hint">The judge must differ from the answer model.</p>
        <div className="check">
          <input
            id="paid"
            type="checkbox"
            checked={prefs.paid_opt_in}
            aria-describedby="paid-hint"
            onChange={(e) => update({ paid_opt_in: e.target.checked })}
          />
          <label htmlFor="paid">Allow paid models</label>
        </div>
        <p id="paid-hint" className="hint">
          Off by default. Paid models cost money per call. Automatic fallbacks never use a paid
          model.
        </p>
      </section>

      <section className="card" aria-labelledby="catalog">
        <h2 id="catalog">Models</h2>
        <p className="hint" id="refreshed">
          Prices in USD. List refreshed {when(catalog.refreshed_at)}.{" "}
        </p>
        <div className="row" style={{ marginTop: 0 }}>
          <button
            type="button"
            aria-disabled={refresh === "busy"}
            onClick={() => refresh !== "busy" && void doRefresh()}
          >
            {refresh === "busy" ? "Refreshing..." : "Refresh model list"}
          </button>
        </div>
        <div role="status">
          {refresh === "ok" && (
            <p className="notice ok">
              <IconCheck />
              <span>Model list refreshed {when(catalog.refreshed_at)}.</span>
            </p>
          )}
          {refresh === "failed" && (
            <p className="notice err">
              <IconWarn />
              <span>Refresh failed. The last saved list is still shown.</span>
            </p>
          )}
        </div>
        <div className="grid2" style={{ marginTop: "1rem" }}>
          <div>
            <label htmlFor="mq">Search by provider or model</label>
            <input
              id="mq"
              type="text"
              value={query}
              placeholder="For example: llama"
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <fieldset className="seg" role="radiogroup" style={{ margin: 0 }}>
            <legend>Show</legend>
            {(["all", "free", "paid"] as const).map((f) => (
              <label key={f}>
                <input
                  type="radio"
                  name="filter"
                  value={f}
                  checked={filter === f}
                  onChange={() => setFilter(f)}
                />
                <span>{f === "all" ? "All" : f === "free" ? "Free" : "Paid"}</span>
              </label>
            ))}
          </fieldset>
        </div>
        <p className="hint" role="status" id="count">
          {shown.length === 0
            ? "No models match."
            : shown.length > SHOW_LIMIT
              ? `Showing ${SHOW_LIMIT} of ${shown.length} models. Search to narrow the list.`
              : `${shown.length} ${shown.length === 1 ? "model" : "models"}.`}
        </p>
        <ul className="models" aria-label="Models">
          {rows.map((m) => {
            const fav = prefs.favorites.includes(m.id);
            const fb = prefs.free_fallbacks.includes(m.id);
            const canFallback = m.free && m.available;
            return (
              <li key={m.id} className="model">
                <div className="model-head">
                  <strong>{m.name}</strong>
                  <span className="muted"> {m.provider}</span>
                  <span className="tag">{m.free ? "Free" : "Paid"}</span>
                  {!m.available && <span className="tag warn">Unavailable</span>}
                  {m.new && <span className="tag">New</span>}
                  {m.price_changed && <span className="tag">Price changed</span>}
                </div>
                <div className="hint">
                  {m.id} - {priceText(m)} - {contextText(m)}
                </div>
                <div className="model-ctl">
                  <label className="inline">
                    <input
                      type="checkbox"
                      checked={fav}
                      onChange={() => update({ favorites: toggle(prefs.favorites, m.id) })}
                    />
                    Favorite <span className="sr">{modelLabel(m)}</span>
                  </label>
                  <label className="inline">
                    <input
                      type="checkbox"
                      checked={fb}
                      disabled={!canFallback && !fb}
                      onChange={() =>
                        update({ free_fallbacks: toggle(prefs.free_fallbacks, m.id) })
                      }
                    />
                    Free fallback <span className="sr">{modelLabel(m)}</span>
                  </label>
                  {(["answer", "judge"] as const).map((role) => {
                    const sel =
                      (role === "answer" ? prefs.answer_model : prefs.judge_model) === m.id;
                    const ok = choosable(m, role);
                    return (
                      <button
                        key={role}
                        type="button"
                        aria-pressed={sel}
                        aria-disabled={!ok && !sel}
                        aria-label={`${sel ? "Selected as" : "Use as"} ${role} model, ${modelLabel(m)}${
                          !ok && !sel ? ` (${why(m, role)})` : ""
                        }`}
                        onClick={() =>
                          ok &&
                          update(role === "answer" ? { answer_model: m.id } : { judge_model: m.id })
                        }
                      >
                        {sel ? `${role === "answer" ? "Answer" : "Judge"} model` : `Use as ${role}`}
                      </button>
                    );
                  })}
                </div>
              </li>
            );
          })}
        </ul>
        {prefs.free_fallbacks.some((id) => !byId.get(id)?.available) && (
          <p className="notice" role="status">
            <IconInfo />
            <span>Some chosen fallbacks are unavailable and will be skipped.</span>
          </p>
        )}
      </section>

      <section aria-labelledby="save-h">
        <h2 id="save-h" className="sr">
          Save
        </h2>
        <div className="row">
          <button
            type="button"
            className="primary"
            aria-disabled={status.kind === "saving"}
            onClick={() => status.kind !== "saving" && void save()}
          >
            Save settings
          </button>
        </div>
        {problem && (
          <p className="notice err" role="alert">
            <IconWarn />
            <span>{problem}</span>
          </p>
        )}
        <div role="status">
          {status.kind === "saving" && <p className="hint">Saving...</p>}
          {status.kind === "saved" && (
            <p className="notice ok">
              <IconCheck />
              <span>Saved. Other devices see this on their next load.</span>
            </p>
          )}
        </div>
        {status.kind === "stale" && (
          <div className="notice err" role="alert">
            <IconWarn />
            <div>
              <strong>Settings changed on another device.</strong> Your edits are kept here.
              <div className="row">
                <button type="button" className="primary" onClick={() => void reapply()}>
                  Keep my edits and continue
                </button>
                <button type="button" onClick={reload}>
                  Discard and reload
                </button>
              </div>
            </div>
          </div>
        )}
        {status.kind === "invalid" && (
          <p className="notice err" role="alert">
            <IconWarn />
            <span>Settings were not saved: {status.message}</span>
          </p>
        )}
        {status.kind === "failed" && (
          <p className="notice err" role="alert">
            <IconWarn />
            <span>Could not save. Your edits are kept. Try again.</span>
          </p>
        )}
      </section>
    </>
  );
}

function ModelOptions({
  models,
  current,
  kind: role,
  choosable,
  why,
  favorites,
}: {
  models: ModelInfo[];
  current: string;
  kind: "answer" | "judge";
  choosable: (m: ModelInfo, r: "answer" | "judge") => boolean;
  why: (m: ModelInfo, r: "answer" | "judge") => string;
  favorites: string[];
}) {
  const eligible = models.filter((m) => m.roles.includes(role));
  const known = eligible.some((m) => m.id === current);
  const listed = eligible.filter((m) => inDropdown(m, current));
  const favs = listed.filter((m) => favorites.includes(m.id));
  const rest = listed.filter((m) => !favorites.includes(m.id));
  const opt = (m: ModelInfo) => (
    <option key={m.id} value={m.id} disabled={!choosable(m, role) && m.id !== current}>
      {modelLabel(m)} - {priceText(m)}
      {!choosable(m, role) ? ` (${why(m, role)})` : ""}
    </option>
  );
  return (
    <>
      {!known && <option value={current}>{current} (unavailable)</option>}
      {favs.length > 0 && <optgroup label="Favorites">{favs.map(opt)}</optgroup>}
      <optgroup label="All models">{rest.map(opt)}</optgroup>
    </>
  );
}
