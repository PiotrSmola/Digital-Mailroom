// Rendering helpers for component and flow tests: the real providers, routes and mock
// API (src/test/server.ts), with the session decided up front.
import type { QueryClient } from '@tanstack/react-query';
import { render, screen, type RenderResult } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider, type RouteObject } from 'react-router';

import { createQueryClient } from '../api/queryClient';
import { queryKeys } from '../api/queryKeys';
import type { User } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { ADMIN } from '../mocks/fixtures';
import { routes as appRoutes } from '../routes';
import { mockDb } from './server';

export { ACCOUNTING_REVIEWER, ADMIN } from '../mocks/fixtures';

/** A query client for tests: no retries, so failures show at once. */
export function createTestQueryClient(): QueryClient {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { ...client.getDefaultOptions().queries, retry: false },
    mutations: { retry: false },
  });
  return client;
}

interface RenderAppOptions {
  /** The signed-in user, or null for no session. Default: the admin. */
  user?: User | null;
  /** Routes to render (default: the app's). */
  routes?: RouteObject[];
  queryClient?: QueryClient;
  /**
   * Put the user into the session cache up front (default). False: the app asks
   * `/api/auth/me` like on a real page load.
   */
  primeSession?: boolean;
}

export interface RenderAppResult extends RenderResult {
  router: ReturnType<typeof createMemoryRouter>;
  queryClient: QueryClient;
  user: ReturnType<typeof userEvent.setup>;
}

/**
 * Renders the app at `path`. With a user, the mock server has a session for them and the
 * session query is primed, so the shell renders without waiting for `/api/auth/me`.
 */
export function renderApp(
  path = '/',
  { user = ADMIN, routes = appRoutes, queryClient = createTestQueryClient(), primeSession = true }: RenderAppOptions = {},
): RenderAppResult {
  mockDb.signInAs(user);
  if (user && primeSession) queryClient.setQueryData(queryKeys.me, user);
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const result = render(
    <AppProviders queryClient={queryClient}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return { ...result, router, queryClient, user: userEvent.setup() };
}

/** Renders any element inside the app providers (query client, session, toasts). */
export function renderWithProviders(ui: ReactNode, { user = ADMIN, queryClient = createTestQueryClient() }: Omit<RenderAppOptions, 'routes'> = {}) {
  mockDb.signInAs(user);
  if (user) queryClient.setQueryData(queryKeys.me, user);
  const result = render(<AppProviders queryClient={queryClient}>{ui}</AppProviders>);
  return { ...result, queryClient, user: userEvent.setup() };
}

/** Waits until the page heading (h1) with `name` is shown. */
export function findPageHeading(name: string | RegExp): Promise<HTMLElement> {
  return screen.findByRole('heading', { level: 1, name });
}

/**
 * Waits for a notification (toast) titled `title`. Its title is a <div>; the same words
 * elsewhere (an entry of the review journal says "Approved the document" too) do not match.
 */
export function findToast(title: string | RegExp): Promise<HTMLElement> {
  // Radix may repeat it in its announcer for a moment: the first match is the notification.
  return screen.findAllByText(title, { selector: 'div' }).then(([first, ...rest]) => first ?? rest[0] ?? Promise.reject(new Error('no toast')));
}
