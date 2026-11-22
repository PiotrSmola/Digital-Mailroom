import type { RouteObject } from 'react-router';

import { AppShell } from './components/AppShell';
import { InboxPage } from './features/inbox/InboxPage';
import { NotFoundPage } from './features/not-found/NotFoundPage';

export const routes: RouteObject[] = [
  {
    element: <AppShell />,
    children: [
      { index: true, element: <InboxPage /> },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
];
