import { useEffect, useRef, type ReactNode } from "react";
import { IconInfo, IconWarn } from "../../layout/icons";
import { navigate, type Path } from "../../layout/router";
import type { Problem } from "./evalText";

export function Notice({
  kind,
  role,
  children,
}: {
  kind?: "err" | "ok";
  role: "status" | "alert";
  children: ReactNode;
}) {
  return (
    <div className={`notice${kind ? ` ${kind}` : ""}`} role={role}>
      {kind === "err" ? <IconWarn /> : <IconInfo />}
      <div>{children}</div>
    </div>
  );
}

export const ProblemNotice = ({
  problem,
  children,
}: {
  problem: Problem;
  children?: ReactNode;
}) => (
  <Notice kind="err" role="alert">
    <strong>{problem.title}</strong>
    {problem.detail ? ` ${problem.detail}` : ""}
    {children}
  </Notice>
);

/** An anchor that navigates in-app without a reload (same pattern as the nav links). */
export function NavLink({
  to,
  primary,
  label,
  children,
}: {
  to: Path;
  primary?: boolean;
  label?: string;
  children: ReactNode;
}) {
  return (
    <a
      href={to}
      aria-label={label}
      className={primary ? "btn primary" : "btn"}
      onClick={(e) => {
        e.preventDefault();
        navigate(to);
      }}
    >
      {children}
    </a>
  );
}

/** Modal confirmation; Cancel holds the initial focus and closing returns focus to the caller. */
export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  cancelLabel = "Cancel",
  busy,
  failed,
  onConfirm,
  onClose,
}: {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  busy: boolean;
  failed: Problem | null;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const dlg = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    dlg.current?.showModal();
    cancel.current?.focus();
  }, []);
  return (
    <dialog ref={dlg} aria-labelledby="confirm-t" onClose={onClose}>
      <h2 id="confirm-t" style={{ marginTop: 0 }}>
        {title}
      </h2>
      {children}
      {failed && (
        <p className="field-err" role="alert">
          {failed.title} {failed.detail}
        </p>
      )}
      <div className="row">
        <button type="button" ref={cancel} onClick={() => dlg.current?.close()}>
          {cancelLabel}
        </button>
        <button
          type="button"
          className="danger"
          aria-disabled={busy}
          onClick={() => !busy && onConfirm()}
        >
          {busy ? "Working..." : confirmLabel}
        </button>
      </div>
    </dialog>
  );
}
