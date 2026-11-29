import { LoaderCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Navigate, Outlet, useLocation } from 'react-router';

import { MAIN_CONTENT_ID } from '../components/layout';
import { ErrorState } from '../components/ui/States';
import { loginPath, useSession } from './session';

/** Full-page frame for the moments before the shell exists (session check). */
function SessionFrame({ children }: { children: ReactNode }) {
  return (
    <main id={MAIN_CONTENT_ID} tabIndex={-1} className="mx-auto grid min-h-dvh w-full max-w-md place-items-center px-4 focus:outline-none">
      {children}
    </main>
  );
}

/**
 * Route guard: the signed-in panel below it, the sign-in screen (with the current URL as
 * the return path) for anyone else.
 */
export function RequireAuth() {
  const { t } = useTranslation();
  const session = useSession();
  const location = useLocation();

  if (session.status === 'loading') {
    return (
      <SessionFrame>
        <p role="status" className="flex items-center gap-3 text-fg-muted">
          <LoaderCircle aria-hidden="true" className="size-5 animate-spin" />
          {t('auth.checking')}
        </p>
      </SessionFrame>
    );
  }
  if (session.status === 'error') {
    return (
      <SessionFrame>
        <ErrorState
          headingLevel={2}
          title={t('auth.sessionCheckFailed')}
          error={session.error}
          onRetry={session.retry}
          className="w-full"
        />
      </SessionFrame>
    );
  }
  if (session.status === 'anonymous') {
    return <Navigate to={loginPath(`${location.pathname}${location.search}${location.hash}`)} replace />;
  }
  return <Outlet />;
}
