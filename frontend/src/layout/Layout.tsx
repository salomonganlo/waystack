import { type ReactNode, useEffect, useRef } from "react";
import { Link, ScrollRestoration, useLocation } from "react-router";
import { NoticeSlot, Notices } from "../notices";

/** One width for the header and the page, so they line up. */
const WIDTH = "mx-auto max-w-4xl px-4 lg:max-w-5xl";

/** The frame of every page. `header`: what stands beside the name, for a signed-in developer. */
export function Layout({ header, children }: { header?: ReactNode; children: ReactNode }) {
  const main = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  const shown = useRef(pathname);
  useEffect(() => {
    // A new page: the keyboard and the screen reader start at its content, as after a page load.
    if (shown.current !== pathname) main.current?.focus();
    shown.current = pathname;
  }, [pathname]);

  return (
    <Notices>
      <a
        href="#content"
        className="sr-only rounded bg-white px-3 py-2 text-sm font-medium text-indigo-700 focus:not-sr-only focus:absolute focus:m-2"
      >
        Skip to the content
      </a>
      <header className="border-b border-slate-200 bg-white">
        <div className={`${WIDTH} flex flex-wrap items-center gap-x-3 gap-y-2 py-4`}>
          <h1 className="text-lg font-bold tracking-tight">
            <Link to="/" className="text-indigo-700 hover:text-indigo-900">
              Waystack
            </Link>
          </h1>
          {header}
        </div>
      </header>
      <main
        id="content"
        ref={main}
        tabIndex={-1}
        className={`${WIDTH} space-y-8 py-8 focus:outline-none`}
      >
        <NoticeSlot />
        {children}
      </main>
      <ScrollRestoration />
    </Notices>
  );
}
