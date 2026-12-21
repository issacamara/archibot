import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { IconBook, IconBookmark, IconGear, IconList, IconMoon, IconSearch } from "./icons";
import { navigate, usePath, type Path } from "./router";
import { ToastProvider } from "./Toasts";

const NAV_TITLES = {
  "/": "Ask",
  "/saved": "Saved answers",
  "/evaluations": "Evaluations",
  "/settings": "Settings",
} as const;

/** Page title for the document; run and setup pages sit under Evaluations in the nav. */
export function titleOf(path: Path): string {
  if (path === "/evaluations/new") return "New evaluation run";
  if (path.includes("/items/")) return "Evaluation review";
  if (path.startsWith("/evaluations/")) return "Evaluation run";
  return NAV_TITLES[path as keyof typeof NAV_TITLES];
}

const prefersDark = () => window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;

/**
 * App shell shared by all screens: skip link, nav, theme toggle, focus-managed main.
 * Add a screen by extending Path, titleOf and the nav list; the theme is never persisted.
 */
export function Shell({ render }: { render: (path: Path) => ReactNode }) {
  const path = usePath();
  const main = useRef<HTMLElement>(null);
  const [dark, setDark] = useState(prefersDark);
  const first = useRef(true);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  }, [dark]);

  useEffect(() => {
    document.title = `${titleOf(path)} - Archibot`;
    if (first.current) first.current = false;
    else main.current?.focus();
  }, [path]);

  const link = (to: keyof typeof NAV_TITLES, icon: ReactNode) => (
    <a
      href={to}
      aria-current={
        path === to || (to === "/evaluations" && path.startsWith("/evaluations/"))
          ? "page"
          : undefined
      }
      onClick={(e: MouseEvent) => {
        e.preventDefault();
        navigate(to);
      }}
    >
      {icon}
      {NAV_TITLES[to]}
    </a>
  );

  return (
    <ToastProvider>
      <a className="skip" href="#main">
        Skip to main content
      </a>
      <div className="shell">
        <aside>
          <div className="brand">
            <span className="logo" aria-hidden="true">
              <IconBook />
            </span>
            Archibot
          </div>
          <nav aria-label="Main">
            {link("/", <IconSearch />)}
            {link("/saved", <IconBookmark />)}
            {link("/evaluations", <IconList />)}
            {link("/settings", <IconGear />)}
          </nav>
          <div className="sp" />
          <button
            type="button"
            className="theme ghost"
            aria-pressed={dark}
            onClick={() => setDark(!dark)}
          >
            <IconMoon />
            <span>{dark ? "Light theme" : "Dark theme"}</span>
          </button>
        </aside>
        <div className="main-col">
          <main id="main" tabIndex={-1} ref={main}>
            {render(path)}
          </main>
        </div>
      </div>
    </ToastProvider>
  );
}
