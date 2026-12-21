import { useEffect, useState } from "react";

export type Path =
  | "/"
  | "/saved"
  | "/settings"
  | "/evaluations"
  | "/evaluations/new"
  | `/evaluations/${string}`
  | `/evaluations/${string}/items/${string}`;

const FIXED = ["/saved", "/settings", "/evaluations", "/evaluations/new"];

const current = (): Path => {
  const p = window.location.pathname.replace(/(.)\/$/, "$1");
  if (FIXED.includes(p)) return p as Path;
  return /^\/evaluations\/[^/]+(\/items\/[^/]+)?$/.test(p) ? (p as Path) : "/";
};

export function navigate(to: Path) {
  if (to !== current()) window.history.pushState(null, "", to);
  window.dispatchEvent(new PopStateEvent("popstate"));
}

/** Client routes via history.pushState; no router library (SAD). */
export function usePath(): Path {
  const [path, setPath] = useState(current);
  useEffect(() => {
    const on = () => setPath(current());
    window.addEventListener("popstate", on);
    return () => window.removeEventListener("popstate", on);
  }, []);
  return path;
}

/** The run id of /evaluations/{id}, or null for every other path. */
export const runIdOf = (p: Path): string | null => {
  const m = /^\/evaluations\/([^/]+)$/.exec(p);
  return m && m[1] !== "new" ? decodeURIComponent(m[1]) : null;
};

/** The run and question of /evaluations/{run}/items/{question}, or null for every other path. */
export const itemOf = (p: Path): { runId: string; itemId: string } | null => {
  const m = /^\/evaluations\/([^/]+)\/items\/([^/]+)$/.exec(p);
  return m ? { runId: decodeURIComponent(m[1]), itemId: decodeURIComponent(m[2]) } : null;
};

/** The address of one question's review. Never ends in a slash (the server redirects those). */
export const itemPath = (runId: string, itemId: string) =>
  `/evaluations/${encodeURIComponent(runId)}/items/${encodeURIComponent(itemId)}` as Path;
