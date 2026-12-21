import { useEffect, useState } from "react";

export type Path = "/" | "/saved" | "/settings";

const current = (): Path => {
  const p = window.location.pathname;
  return p === "/saved" || p === "/settings" ? p : "/";
};

export function navigate(to: Path) {
  if (to !== current()) window.history.pushState(null, "", to);
  window.dispatchEvent(new PopStateEvent("popstate"));
}

/** Three routes via history.pushState; no router library (SAD). */
export function usePath(): Path {
  const [path, setPath] = useState(current);
  useEffect(() => {
    const on = () => setPath(current());
    window.addEventListener("popstate", on);
    return () => window.removeEventListener("popstate", on);
  }, []);
  return path;
}
