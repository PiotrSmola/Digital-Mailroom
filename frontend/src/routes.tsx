import { lazy, Suspense, type ComponentType, type LazyExoticComponent } from 'react';
import type { RouteObject } from 'react-router';

import { RequireAuth } from './auth/RequireAuth';
import { AppShell } from './components/AppShell';
import { RouteLoading } from './components/RouteLoading';
import { RouteErrorPage } from './features/errors/RouteErrorPage';
import { InboxPage } from './features/inbox/InboxPage';
import { LoginPage } from './features/login/LoginPage';
import { NotFoundPage } from './features/not-found/NotFoundPage';

// The inbox is where everyone lands, so it ships with the shell. The other views load
// their code on first visit (each its own chunk: the document view with its form and
// schema, the statistics with their charts), which keeps the first download small.
const DocumentPage = lazy(async () => ({ default: (await import('./features/document/DocumentPage')).DocumentPage }));
const FailedPage = lazy(async () => ({ default: (await import('./features/failed/FailedPage')).FailedPage }));
const StatsPage = lazy(async () => ({ default: (await import('./features/stats/StatsPage')).StatsPage }));

/** A lazily loaded view with a calm placeholder while its code arrives. */
function lazyElement(Page: LazyExoticComponent<ComponentType>) {
  return (
    <Suspense fallback={<RouteLoading />}>
      <Page />
    </Suspense>
  );
}

/** Routes that exist only in development (the UI kit catalogue); never in a build. */
const devRoutes: RouteObject[] = import.meta.env.DEV
  ? [
      {
        path: 'dev/kit',
        lazy: async () => ({ Component: (await import('./features/kit/KitPage')).KitPage }),
      },
    ]
  : [];

/** The signed-in views, rendered inside the shell. */
export const appRoutes: RouteObject[] = [
  { index: true, element: <InboxPage /> },
  { path: 'documents/:id', element: lazyElement(DocumentPage) },
  { path: 'failed', element: lazyElement(FailedPage) },
  { path: 'stats', element: lazyElement(StatsPage) },
  ...devRoutes,
  { path: '*', element: <NotFoundPage /> },
];

export const routes: RouteObject[] = [
  {
    path: '/login',
    element: <LoginPage />,
    errorElement: <RouteErrorPage standalone />,
  },
  {
    // Everything else needs a session; without one, the sign-in screen with a return path.
    element: <RequireAuth />,
    errorElement: <RouteErrorPage standalone />,
    children: [
      {
        element: <AppShell />,
        // Only reached when the shell itself fails to render.
        errorElement: <RouteErrorPage standalone />,
        children: [
          {
            // Errors in a page render inside the shell, which keeps the header.
            errorElement: <RouteErrorPage />,
            children: appRoutes,
          },
        ],
      },
    ],
  },
];
