import type { RouteObject } from 'react-router';

import { AppShell } from './components/AppShell';
import { RouteErrorPage } from './features/errors/RouteErrorPage';
import { InboxPage } from './features/inbox/InboxPage';
import { NotFoundPage } from './features/not-found/NotFoundPage';

export const routes: RouteObject[] = [
  {
    element: <AppShell />,
    // Only reached when the shell itself fails to render.
    errorElement: <RouteErrorPage standalone />,
    children: [
      {
        // Errors in a page render inside the shell, which keeps the header.
        errorElement: <RouteErrorPage />,
        children: [
          { index: true, element: <InboxPage /> },
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
];
