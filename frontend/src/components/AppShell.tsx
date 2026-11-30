import { FlaskConical } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, Outlet, ScrollRestoration, useLocation } from 'react-router';

import { mocksActive } from '@mocks/start';
import { BrandMark } from './BrandMark';
import { DisplaySettings } from './DisplaySettings';
import { MAIN_CONTENT_ID } from './layout';
import { LiveStatusNotice, LiveUpdates } from './shell/LiveUpdates';
import { MainNav } from './shell/MainNav';
import { MobileNav } from './shell/MobileNav';
import { UserMenu } from './shell/UserMenu';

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

/**
 * The signed-in frame: a header (menu button below 1024 px, brand, display settings,
 * account menu), the side navigation from 1024 px, and the page in <main>. It also keeps
 * the live-updates socket open while mounted.
 */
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

      <LiveUpdates />

      <header className="sticky top-0 z-30 border-b border-border bg-surface">
        <div className="flex min-h-[var(--dm-header-height)] items-center gap-3 px-4 sm:px-6">
          <MobileNav />
          <Link to="/" className="flex min-h-11 min-w-0 items-center rounded-md no-underline">
            <BrandMark compact />
          </Link>
          <div className="ml-auto flex items-center gap-3">
            <DisplaySettings className="max-lg:hidden" />
            <UserMenu />
          </div>
        </div>
      </header>

      <div className="flex flex-1">
        {/* The column runs the full page height; its content stays in view while scrolling. */}
        <aside className="w-[var(--dm-sidebar-width)] shrink-0 border-r border-border bg-surface max-lg:hidden">
          <div className="sticky top-[var(--dm-header-height)] flex h-[calc(100dvh-var(--dm-header-height))] flex-col px-3 py-5">
            <div className="-m-1 min-h-0 flex-1 overflow-y-auto p-1">
              <MainNav />
            </div>
            {/* Pinned to the bottom of the sidebar, below a rule, whatever the nav's height. */}
            {mocksActive ? (
              <p className="mt-4 flex shrink-0 items-center gap-2 border-t border-border px-3 pt-4 text-sm text-fg-muted">
                <FlaskConical aria-hidden="true" className="size-4 shrink-0" />
                {t('auth.mockTitle')}
              </p>
            ) : null}
          </div>
        </aside>

        <main
          ref={mainRef}
          id={MAIN_CONTENT_ID}
          tabIndex={-1}
          className="mx-auto w-full max-w-6xl min-w-0 flex-1 px-4 py-6 focus:outline-none sm:px-6 sm:py-8 lg:px-10"
        >
          <LiveStatusNotice />
          <Outlet />
        </main>
      </div>

      {/* Scroll to the top on navigation; restore the position on back/forward. */}
      <ScrollRestoration />
    </div>
  );
}
