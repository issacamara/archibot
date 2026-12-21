import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { IconBook, IconBookmark, IconGear, IconMoon, IconSearch } from "./icons";
import { navigate, usePath, type Path } from "./router";
import { ToastProvider } from "./Toasts";

const TITLES: Record<Path, string> = {
  "/": "Ask",
  "/saved": "Saved answers",
  "/settings": "Settings",
};

const prefersDark = () => window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;

/**
 * App shell shared by all screens: skip link, nav, theme toggle, focus-managed main.
 * Add a screen by extending Path, TITLES and the nav list; the theme is never persisted.
 */
export function Shell({ screens }: { screens: Record<Path, ReactNode> }) {
  const path = usePath();
  const main = useRef<HTMLElement>(null);
  const [dark, setDark] = useState(prefersDark);
  const first = useRef(true);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  }, [dark]);

  useEffect(() => {
    document.title = `${TITLES[path]} - Archibot`;
    if (first.current) first.current = false;
    else main.current?.focus();
  }, [path]);

  const link = (to: Path, icon: ReactNode) => (
    <a
      href={to}
      aria-current={path === to ? "page" : undefined}
      onClick={(e: MouseEvent) => {
        e.preventDefault();
        navigate(to);
      }}
    >
      {icon}
      {TITLES[to]}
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
            {screens[path]}
          </main>
        </div>
      </div>
    </ToastProvider>
  );
}
