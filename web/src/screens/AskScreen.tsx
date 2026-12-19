import { useRef, useState, type KeyboardEvent } from "react";
import { ask, type AskRequest } from "../api/client";
import { IconSearch } from "../layout/icons";
import { AnswerPanel, EXAMPLES, failureFrom, type Phase } from "./AnswerPanel";

type Mode = AskRequest["mode"];
type Form = NonNullable<AskRequest["form"]>;

export function AskScreen() {
  const [mode, setMode] = useState<Mode>("study");
  const [form, setForm] = useState<Form>("explanation");
  const [question, setQuestion] = useState("");
  const [empty, setEmpty] = useState(false);
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const field = useRef<HTMLTextAreaElement>(null);
  const last = useRef<AskRequest | null>(null);
  const loading = phase.kind === "loading";

  async function run(req: AskRequest) {
    last.current = req;
    setPhase({ kind: "loading" });
    try {
      const result = await ask(req);
      // One clarification only: a second one (or one in Study mode) is not shown.
      const extra = result.status === "clarify" && (req.mode !== "scenario" || !!req.clarification);
      setPhase(extra ? { kind: "failed", reason: "error" } : { kind: "result", result, req });
    } catch (e) {
      setPhase({ kind: "failed", reason: failureFrom(e) });
    }
  }

  function submit() {
    if (loading) return;
    if (!question.trim()) {
      setEmpty(true);
      field.current?.focus();
      return;
    }
    setEmpty(false);
    void run(mode === "study" ? { mode, form, question } : { mode, question });
  }

  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submit();
    }
  };

  function useExample(i: number) {
    setQuestion(EXAMPLES[i]);
    setMode(i === 1 ? "scenario" : "study");
    setEmpty(false);
    field.current?.focus();
  }

  return (
    <>
      <h1>Ask the book</h1>
      <p className="lead">
        Answers come from your DAMA-DMBOK2 copy, with a citation, or the app says the book does not
        cover it.
      </p>
      <div className="compose">
        <fieldset className="seg" role="radiogroup">
          <legend>Mode</legend>
          {(["study", "scenario"] as const).map((m) => (
            <label key={m}>
              <input
                type="radio"
                name="mode"
                value={m}
                checked={mode === m}
                onChange={() => setMode(m)}
              />
              <span>{m === "study" ? "Study" : "Scenario"}</span>
            </label>
          ))}
        </fieldset>
        {mode === "study" && (
          <div style={{ marginBottom: "1rem" }}>
            <label htmlFor="form">Form</label>
            <select id="form" value={form} onChange={(e) => setForm(e.target.value as Form)}>
              <option value="explanation">Explanation</option>
              <option value="example">Example</option>
              <option value="reference">Reference</option>
            </select>
          </div>
        )}
        <p style={{ margin: "0 0 .4rem" }}>
          <label htmlFor="q">{mode === "study" ? "Your question" : "Your scenario"}</label>
        </p>
        <textarea
          id="q"
          ref={field}
          value={question}
          maxLength={2000}
          placeholder="Type here..."
          aria-invalid={empty || undefined}
          aria-describedby={empty ? "hint qerr" : "hint"}
          onChange={(e) => {
            setQuestion(e.target.value);
            if (empty && e.target.value.trim()) setEmpty(false);
          }}
          onKeyDown={onKeyDown}
        />
        <p id="hint" className="hint">
          Ctrl or Cmd+Enter to ask.
        </p>
        {empty && (
          <p id="qerr" className="field-err">
            Enter a question
          </p>
        )}
        <div className="row">
          <button type="button" className="primary" aria-disabled={loading} onClick={submit}>
            <IconSearch />
            Ask
          </button>
        </div>
      </div>
      <AnswerPanel
        phase={phase}
        onExample={useExample}
        onRetry={() => last.current && void run(last.current)}
        onContinue={(reply) => {
          const prev = last.current;
          if (!prev || phase.kind !== "result") return;
          void run({
            ...prev,
            clarification: { question: phase.result.clarification_question ?? "", reply },
          });
        }}
      />
    </>
  );
}
