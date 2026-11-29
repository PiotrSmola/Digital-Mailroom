import type { RouteObject } from 'react-router';

import { RequireAuth } from './auth/RequireAuth';
import { AppShell } from './components/AppShell';
import { DocumentPage } from './features/document/DocumentPage';
import { RouteErrorPage } from './features/errors/RouteErrorPage';
import { FailedPage } from './features/failed/FailedPage';
import { InboxPage } from './features/inbox/InboxPage';
import { LoginPage } from './features/login/LoginPage';
import { NotFoundPage } from './features/not-found/NotFoundPage';
import { StatsPage } from './features/stats/StatsPage';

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
  { path: 'documents/:id', element: <DocumentPage /> },
  { path: 'failed', element: <FailedPage /> },
  { path: 'stats', element: <StatsPage /> },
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
