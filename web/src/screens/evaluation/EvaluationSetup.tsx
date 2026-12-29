import { useEffect, useMemo, useRef, useState } from "react";
import {
  getSettings,
  listModels,
  listQuestions,
  startRun,
  type EvaluationQuestion,
  type ModelCatalog,
  type ModelInfo,
  type QuestionBank,
  type Settings,
} from "../../api/client";
import { navigate } from "../../layout/router";
import { modelLabel, priceText, inDropdown } from "../models";
import { NavLink, Notice, ProblemNotice } from "./parts";
import { countText, problemFrom, type Problem } from "./evalText";

const CATEGORY_LABEL: Record<EvaluationQuestion["category"], string> = {
  study: "Study questions",
  comparisons: "Comparisons",
  definitions: "Definitions",
  explanations: "Explanations",
  scenarios: "Scenarios",
  reliability: "Reliability",
  adversarial: "Adversarial",
};

type Data = { bank: QuestionBank; settings: Settings; catalog: ModelCatalog };
type Role = "answer" | "judge";

/** New run (BR-017, UX-021): question selection, model choices from Settings, start. */
export function EvaluationSetup() {
  const [data, setData] = useState<Data | "loading" | Problem>("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    Promise.all([listQuestions(), getSettings(), listModels()]).then(
      ([bank, settings, catalog]) => live && setData({ bank, settings, catalog }),
      (e) => live && setData(problemFrom(e, "Loading the setup")),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  if (data === "loading")
    return (
      <>
        <h1>New evaluation run</h1>
        <p className="load-label" role="status">
          Loading questions and models...
        </p>
      </>
    );
  if ("title" in data)
    return (
      <>
        <h1>New evaluation run</h1>
        <ProblemNotice problem={data}>
          <div className="row">
            <button
              type="button"
              className="primary"
              onClick={() => {
                setData("loading");
                setAttempt(attempt + 1);
              }}
            >
              Retry
            </button>
          </div>
        </ProblemNotice>
      </>
    );
  return <Setup data={data} />;
}

function Setup({ data }: { data: Data }) {
  const { bank, settings, catalog } = data;
  const byCategory = useMemo(() => {
    const groups = new Map<EvaluationQuestion["category"], EvaluationQuestion[]>();
    for (const q of bank.items) groups.set(q.category, [...(groups.get(q.category) ?? []), q]);
    return [...groups.entries()];
  }, [bank]);
  const known = useMemo(() => new Set(bank.items.map((q) => q.id)), [bank]);

  // Selection survives a category being collapsed: it lives here, not in the <details>.
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(settings.question_ids.filter((id) => known.has(id))),
  );
  const [answer, setAnswer] = useState(settings.answer_model);
  const [judge, setJudge] = useState(settings.judge_model);
  const [phase, setPhase] = useState<"idle" | "starting">("idle");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [invalid, setInvalid] = useState("");
  const keyRef = useRef<{ body: string; key: string } | null>(null);
  const alertRef = useRef<HTMLDivElement>(null);

  const byId = useMemo(() => new Map(catalog.models.map((m) => [m.id, m])), [catalog]);
  const count = selected.size;

  const toggle = (ids: string[], on: boolean) =>
    setSelected((s) => {
      const next = new Set(s);
      for (const id of ids) {
        if (on) next.add(id);
        else next.delete(id);
      }
      return next;
    });

  const choosable = (m: ModelInfo, role: Role) =>
    m.available && m.roles.includes(role) && (m.free || settings.paid_opt_in);
  const why = (m: ModelInfo, role: Role) =>
    !m.available
      ? "Unavailable"
      : !m.roles.includes(role)
        ? `Not ${role}-compatible`
        : !m.free && !settings.paid_opt_in
          ? "Needs paid opt-in in Settings"
          : "";

  function check(): string {
    if (count === 0) return "Select at least one question.";
    if (answer === judge) return "The judge must be a different model from the answer model.";
    for (const [role, id] of [
      ["answer", answer],
      ["judge", judge],
    ] as const) {
      const m = byId.get(id);
      if (!m || !m.available) return `The ${role} model is not available. Choose another.`;
      if (!m.roles.includes(role)) return `The ${role} model cannot fill that role.`;
      if (!m.free && !settings.paid_opt_in)
        return `The ${role} model is paid. Turn on paid models in Settings or choose a free one.`;
    }
    return "";
  }

  async function start() {
    const err = check();
    setInvalid(err);
    setProblem(null);
    if (err) return;
    // Selection order follows the bank so the run order is stable.
    const body = {
      bank_version: bank.bank_version,
      question_ids: bank.items.filter((q) => selected.has(q.id)).map((q) => q.id),
      answer_model: answer,
      judge_model: judge,
    };
    const json = JSON.stringify(body);
    // The same body keeps the same key, so retrying a failed start cannot create a second run.
    if (keyRef.current?.body !== json) keyRef.current = { body: json, key: crypto.randomUUID() };
    setPhase("starting");
    try {
      const run = await startRun(body, keyRef.current.key);
      navigate(`/evaluations/${run.id}`);
    } catch (e) {
      setProblem(problemFrom(e, "Starting the run"));
      setPhase("idle");
      queueMicrotask(() => alertRef.current?.focus());
    }
  }

  const model = (
    id: string,
    setId: (v: string) => void,
    role: Role,
    label: string,
    dom: string,
  ) => {
    const eligible = catalog.models.filter((m) => m.roles.includes(role));
    const listed = eligible.filter((m) => inDropdown(m, id));
    const favs = listed.filter((m) => settings.favorites.includes(m.id));
    const rest = listed.filter((m) => !settings.favorites.includes(m.id));
    const has = eligible.some((m) => m.id === id);
    const opt = (m: ModelInfo) => (
      <option key={m.id} value={m.id} disabled={!choosable(m, role) && m.id !== id}>
        {modelLabel(m)} - {priceText(m)}
        {!choosable(m, role) ? ` (${why(m, role)})` : ""}
      </option>
    );
    return (
      <div>
        <label htmlFor={dom}>{label}</label>
        <select id={dom} value={id} onChange={(e) => setId(e.target.value)}>
          {!has && <option value={id}>{id} (unavailable)</option>}
          {favs.length > 0 && <optgroup label="Favorites">{favs.map(opt)}</optgroup>}
          <optgroup label="All models">{rest.map(opt)}</optgroup>
        </select>
      </div>
    );
  };

  const label = `Run ${countText(count, "question")}`;
  return (
    <>
      <h1>New evaluation run</h1>
      <p className="lead">
        Choose questions and the models that answer and grade them. The run starts at once and keeps
        going if you close the browser.
      </p>

      <section className="card" aria-labelledby="setup-models">
        <h2 id="setup-models">Models</h2>
        <div className="grid2">
          {model(answer, setAnswer, "answer", "Answer model", "run-answer")}
          {model(judge, setJudge, "judge", "Judge model", "run-judge")}
        </div>
        <p className="hint">
          Defaults come from Settings. The judge must differ from the answer model. Both choices are
          saved with the run.{" "}
          <a
            href="/settings"
            onClick={(e) => {
              e.preventDefault();
              navigate("/settings");
            }}
          >
            Change defaults in Settings
          </a>
          .
        </p>
      </section>

      <section className="card" aria-labelledby="setup-questions">
        <h2 id="setup-questions">Questions</h2>
        <div className="check">
          <input
            id="all"
            type="checkbox"
            checked={count === bank.items.length}
            ref={(el) => {
              if (el) el.indeterminate = count > 0 && count < bank.items.length;
            }}
            onChange={(e) =>
              toggle(
                bank.items.map((q) => q.id),
                e.target.checked,
              )
            }
          />
          <label htmlFor="all">Select all {bank.items.length} questions</label>
        </div>
        <p id="selected-count" className="hint" role="status">
          {count} of {bank.items.length} questions selected
        </p>
        {byCategory.map(([cat, qs]) => (
          <CategoryGroup
            key={cat}
            id={cat}
            title={CATEGORY_LABEL[cat]}
            questions={qs}
            selected={selected}
            onToggle={toggle}
          />
        ))}
      </section>

      {invalid && (
        <p className="field-err" role="alert" id="setup-invalid">
          {invalid}
        </p>
      )}
      {problem && (
        <div ref={alertRef} tabIndex={-1}>
          <ProblemNotice problem={problem}>
            <div className="row">
              <NavLink to="/evaluations">View runs</NavLink>
            </div>
          </ProblemNotice>
        </div>
      )}
      {phase === "starting" && <Notice role="status">Starting the run...</Notice>}
      <div className="row">
        <button
          type="button"
          className="primary"
          disabled={count === 0}
          aria-disabled={phase === "starting"}
          onClick={() => phase === "idle" && void start()}
        >
          {count === 0 ? "Run 0 questions" : label}
        </button>
        <NavLink to="/evaluations">Cancel</NavLink>
      </div>
    </>
  );
}

function CategoryGroup({
  id,
  title,
  questions,
  selected,
  onToggle,
}: {
  id: string;
  title: string;
  questions: EvaluationQuestion[];
  selected: Set<string>;
  onToggle: (ids: string[], on: boolean) => void;
}) {
  const ids = questions.map((q) => q.id);
  const n = ids.filter((i) => selected.has(i)).length;
  return (
    <div className="cat">
      <div className="check">
        <input
          id={`cat-${id}`}
          type="checkbox"
          checked={n === ids.length}
          ref={(el) => {
            if (el) el.indeterminate = n > 0 && n < ids.length;
          }}
          onChange={(e) => onToggle(ids, e.target.checked)}
        />
        <label htmlFor={`cat-${id}`}>
          Select all in {title} ({n} of {ids.length} selected)
        </label>
      </div>
      <details>
        <summary>Show {title}</summary>
        <fieldset className="qs">
          <legend className="sr">{title}</legend>
          {questions.map((q) => (
            <div className="check" key={q.id}>
              <input
                id={`q-${q.id}`}
                type="checkbox"
                checked={selected.has(q.id)}
                onChange={(e) => onToggle([q.id], e.target.checked)}
              />
              <label htmlFor={`q-${q.id}`}>
                <span className="qid">{q.id}</span> {q.question}
              </label>
            </div>
          ))}
        </fieldset>
      </details>
    </div>
  );
}
