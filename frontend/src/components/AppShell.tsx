import { Mail } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, Outlet, ScrollRestoration, useLocation } from 'react-router';

import { ORGANIZATION_NAME } from '../config/organization';
import { LanguageSwitcher } from './LanguageSwitcher';
import { MAIN_CONTENT_ID } from './layout';
import { ThemeSwitcher } from './ThemeSwitcher';

/**
 * After client-side navigation, move focus to the new page's <h1> (see PageHeading), so
 * screen readers announce the page and keyboard users continue from its top. Falls back
 * to <main> when a view has no focusable heading. Only path changes count (not query or
 * hash), and the initial page load keeps the browser's default focus; comparing paths
 * also survives StrictMode's double effect run.
 */
function useFocusPageOnNavigation() {
  const { pathname } = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  const previousPathname = useRef(pathname);

  useEffect(() => {
    if (previousPathname.current === pathname) return;
    previousPathname.current = pathname;
    const main = mainRef.current;
    if (!main) return;
    const heading = main.querySelector<HTMLElement>('h1[tabindex="-1"]');
    (heading ?? main).focus({ preventScroll: true });
  }, [pathname]);

  return mainRef;
}

export function AppShell() {
  const { t } = useTranslation();
  const mainRef = useFocusPageOnNavigation();

  return (
    <div className="flex min-h-dvh flex-col">
      <a
        href={`#${MAIN_CONTENT_ID}`}
        className={[
          'sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50',
          'focus:inline-flex focus:min-h-11 focus:items-center focus:rounded-md focus:px-4',
          'focus:bg-accent focus:text-on-accent focus:no-underline',
        ].join(' ')}
      >
        {t('app.skipToContent')}
      </a>

      <header className="border-b border-border bg-surface">
        <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-2 sm:px-6">
          <Link
            to="/"
            className="flex min-h-11 min-w-0 items-center gap-3 rounded-md text-fg no-underline hover:text-fg"
          >
            <span className="grid size-9 shrink-0 place-items-center rounded-md bg-accent text-on-accent">
              <Mail aria-hidden="true" className="size-5" />
            </span>
            <span className="flex min-w-0 flex-col leading-tight">
              <span className="font-semibold">{t('app.name')}</span>
              {/* Wraps instead of truncating: narrow screens and enlarged text keep it all. */}
              <span className="text-sm break-words text-fg-muted">{ORGANIZATION_NAME}</span>
            </span>
          </Link>

          <div
            role="group"
            aria-label={t('header.settings')}
            className="flex flex-wrap items-center gap-2"
          >
            <ThemeSwitcher />
            <LanguageSwitcher />
          </div>
        </div>
      </header>

      <main
        ref={mainRef}
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 focus:outline-none sm:px-6 sm:py-8"
      >
        <Outlet />
      </main>

      {/* Scroll to the top on navigation; restore the position on back/forward. */}
      <ScrollRestoration />
    </div>
  );
}
