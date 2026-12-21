import { useEffect, useRef, useState } from "react";
import {
  ApiError,
  createEntry,
  type AskRequest,
  type AskResult,
  type Citation,
} from "../api/client";
import { IconBook, IconBookmark, IconCheck, IconInfo, IconWarn } from "../layout/icons";
import { useToast } from "../layout/Toasts";
import { FALLBACK_WORDS } from "./models";

export const EXAMPLES = [
  "What does the book say about the purpose of a data governance council?",
  "Scenario: a fictional team Acme Ltd has two customer lists with different IDs. What is a first step?",
  "Explain the idea of a data quality dimension.",
];

export type Failure = "busy" | "daily_limit" | "model" | "error";
export type Phase =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "failed"; reason: Failure; retryAfter?: number }
  | { kind: "result"; result: AskResult; req: AskRequest };

const FORM_LABEL = {
  explanation: "Explanation",
  example: "Example",
  reference: "Reference",
} as const;

export const formatCitation = (c: Citation) =>
  `DAMA-DMBOK2, ${c.chapter}, section "${c.section}", page ${c.page}`;

const Notice = ({
  kind,
  role,
  children,
}: {
  kind?: "err";
  role: "status" | "alert";
  children: React.ReactNode;
}) => (
  <div className={`notice${kind ? ` ${kind}` : ""}`} role={role}>
    {kind ? <IconWarn /> : <IconInfo />}
    <div>{children}</div>
  </div>
);

export function failureFrom(e: unknown): Failure {
  if (e instanceof ApiError && e.status === 503 && e.code === "busy") return "busy";
  if (e instanceof ApiError && e.status === 429) return "daily_limit";
  if (e instanceof ApiError && e.status === 422) return "model";
  return "error";
}

/** "about 5 hours" / "about 20 minutes" from a Retry-After in seconds. */
export function waitText(seconds: number): string {
  if (seconds >= 5400) return `about ${Math.round(seconds / 3600)} hours`;
  if (seconds >= 90) return `about ${Math.round(seconds / 60)} minutes`;
  return "a minute";
}

/** Text stored by Save: the answer, plus the open part of a partial answer. */
export const answerText = (r: AskResult) =>
  r.status === "answered_partial"
    ? `${r.supported ?? ""}\n\nWhat the book leaves open: ${r.open ?? ""}`.trim()
    : (r.answer ?? "");

/** Model evidence: always says which model answered when one was requested (BR-017). */
function ModelLine({ result }: { result: AskResult }) {
  const { requested_model: want, actual_model: got, fallback_reason: why } = result;
  if (!want) return null;
  if (!got)
    return (
      <p className="notice" role="status">
        <IconInfo />
        <span>No model was called for this result. Requested: {want}.</span>
      </p>
    );
  if (got === want && !why)
    return (
      <p className="hint" data-testid="model-line">
        Answered by {got}.
      </p>
    );
  return (
    <p className="notice" role="status" data-testid="model-line">
      <IconInfo />
      <span>
        <strong>Fallback used.</strong> Answered by {got} instead of {want}
        {why ? ` because ${FALLBACK_WORDS[why] ?? why}` : ""}.
      </span>
    </p>
  );
}

function Answered({ result, req }: { result: AskResult; req: AskRequest }) {
  const toast = useToast();
  const [save, setSave] = useState<"idle" | "saving" | "saved" | "failed">("idle");
  const citations = result.citations ?? [];
  const partial = result.status === "answered_partial";

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(citations.map(formatCitation).join("\n"));
      toast("Citation copied.");
    } catch {
      toast("Could not copy. Select the citation text instead.");
    }
  };
  const onSave = async () => {
    setSave("saving");
    try {
      await createEntry({
        question: req.question,
        answer: answerText(result),
        citation_ids: [...new Set(citations.flatMap((c) => c.chunk_ids))],
      });
      setSave("saved");
    } catch {
      setSave("failed");
    }
  };

  return (
    <>
      <div className="card">
        <span className="tag">
          {partial ? "Partial answer" : FORM_LABEL[req.form ?? "explanation"]}
        </span>
        <div className="answer">
          {partial ? (
            <>
              <h2>What the book supports</h2>
              <p>{result.supported}</p>
              <h2>What the book leaves open</h2>
              <p>{result.open}</p>
              {result.no_rule && (
                <p>
                  <strong>The book gives no sequence or rule for this.</strong>
                </p>
              )}
            </>
          ) : (
            <p>{result.answer}</p>
          )}
        </div>
        {result.not_from_book && (
          <div className="cite">
            <IconInfo />
            <div>
              <b>Not from the book</b>
              {result.not_from_book}
            </div>
          </div>
        )}
        <ModelLine result={result} />
        <div className="cite">
          <IconBook />
          <div>
            <b>Citation</b>
            {citations.map((c) => (
              <div key={c.chunk_ids.join()}>{formatCitation(c)}</div>
            ))}
          </div>
        </div>
      </div>
      <div className="row" style={{ marginTop: 0 }}>
        <button type="button" onClick={copy}>
          Copy citation
        </button>
        {/* aria-disabled (not disabled) so focus stays on the button after it is used */}
        <button
          type="button"
          className="primary"
          aria-disabled={save === "saving" || save === "saved"}
          onClick={() => save !== "saving" && save !== "saved" && onSave()}
        >
          {save === "saved" ? (
            <>
              <IconCheck />
              Saved
            </>
          ) : (
            <>
              <IconBookmark />
              Save answer
            </>
          )}
        </button>
      </div>
      {save === "saved" && (
        <p className="notice ok" role="status" style={{ marginTop: "1rem" }}>
          <IconCheck />
          <span>Saved to Saved answers.</span>
        </p>
      )}
      {save === "failed" && (
        <p className="notice err" role="alert" style={{ marginTop: "1rem" }}>
          <IconWarn />
          <span>Could not save. Try again.</span>
        </p>
      )}
    </>
  );
}

function Clarify({
  question,
  onContinue,
}: {
  question: string;
  onContinue: (reply: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [empty, setEmpty] = useState(false);
  useEffect(() => input.current?.focus(), []);
  return (
    <div className="card">
      <span className="tag">One question first</span>
      <p>
        <label htmlFor="cr">{question}</label>
      </p>
      <input
        type="text"
        id="cr"
        ref={input}
        maxLength={1000}
        aria-invalid={empty || undefined}
        aria-describedby={empty ? "cr-err" : undefined}
      />
      {empty && (
        <p id="cr-err" className="field-err">
          Enter a reply
        </p>
      )}
      <div className="row">
        <button
          type="button"
          className="primary"
          onClick={() => {
            const reply = input.current?.value.trim() ?? "";
            if (!reply) {
              setEmpty(true);
              input.current?.focus();
            } else onContinue(reply);
          }}
        >
          Continue
        </button>
      </div>
    </div>
  );
}

const FAILURE_TEXT: Record<Failure, string> = {
  busy: "The service is busy, try later.",
  daily_limit: "The daily limit of questions is reached. Try again tomorrow.",
  model: "That model cannot be used right now. Choose another model or use the default.",
  error: "Something went wrong.",
};

export function AnswerPanel({
  phase,
  onExample,
  onRetry,
  onContinue,
}: {
  phase: Phase;
  onExample: (i: number) => void;
  onRetry: () => void;
  onContinue: (reply: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const retry = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (phase.kind === "idle") return;
    const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    ref.current?.scrollIntoView?.({ block: "start", behavior: calm ? "auto" : "smooth" });
    if (phase.kind === "failed") retry.current?.focus();
  }, [phase]);

  let body;
  if (phase.kind === "idle") {
    body = (
      <div className="card empty">
        <div className="art">
          <IconBookmark />
        </div>
        <h2 style={{ marginTop: 0 }}>Nothing asked yet</h2>
        <p className="lead" style={{ marginBottom: 0 }}>
          Type a question above, or start from an example (fictional values; it fills the box and
          does not submit).
        </p>
        <div className="chips">
          {EXAMPLES.map((e, i) => (
            <button type="button" key={e} onClick={() => onExample(i)}>
              {e}
            </button>
          ))}
        </div>
      </div>
    );
  } else if (phase.kind === "loading") {
    body = (
      <div className="card">
        <p className="load-label">Searching the book...</p>
        <div className="sk" aria-hidden="true">
          <i />
          <i />
          <i />
        </div>
      </div>
    );
  } else if (phase.kind === "failed") {
    body = (
      <Notice kind="err" role="alert">
        <strong>{FAILURE_TEXT[phase.reason]}</strong>
        {phase.reason === "daily_limit" && phase.retryAfter
          ? ` The limit resets at 00:00 UTC, in ${waitText(phase.retryAfter)}.`
          : ""}{" "}
        Your question is kept.
        {phase.reason !== "daily_limit" && phase.reason !== "model" && (
          <div className="row" style={{ marginTop: ".6rem" }}>
            <button type="button" className="primary" ref={retry} onClick={onRetry}>
              Retry
            </button>
          </div>
        )}
      </Notice>
    );
  } else {
    const { result, req } = phase;
    if (result.status === "out_of_scope") {
      body = (
        <>
          <Notice role="status">
            <strong>Out of scope.</strong> This is not covered by the book, so no answer is given.
          </Notice>
          <ModelLine result={result} />
        </>
      );
    } else if (result.status === "no_passage") {
      body = (
        <>
          <Notice role="status">
            <strong>No passage found.</strong> No passage was found for this in the book. Try
            rephrasing.
          </Notice>
          <ModelLine result={result} />
        </>
      );
    } else if (result.status === "clarify") {
      body = <Clarify question={result.clarification_question ?? ""} onContinue={onContinue} />;
    } else {
      // key resets the Save state when a new answer replaces this one
      body = <Answered key={JSON.stringify([req, result])} result={result} req={req} />;
    }
  }

  return (
    <div
      id="panel"
      ref={ref}
      aria-live="polite"
      aria-atomic="false"
      aria-busy={phase.kind === "loading"}
    >
      {body}
    </div>
  );
}
