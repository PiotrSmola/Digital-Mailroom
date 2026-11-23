/* eslint-disable @typescript-eslint/no-confusing-void-expression -- QA tests index into known fixtures and use one-line callbacks */
// QA: sign-in validation and error handling, return paths, the guard on every route,
// sign-out, session end by REST/GraphQL 401 and by WebSocket 4401, and what the navigation
// shows per role. See auth.test.tsx for the basic flows.
import { act, screen, waitFor, within } from '@testing-library/react';
import { delay, http, HttpResponse, ws } from 'msw';
import { describe, expect, it, onTestFinished } from 'vitest';

import type { RouteObject } from 'react-router';

import { notifySessionExpired } from '../api/session';
import { AppShell } from '../components/AppShell';
import { Page } from '../components/Page';
import { LoginPage } from '../features/login/LoginPage';
import { NotFoundPage } from '../features/not-found/NotFoundPage';
import { changeLanguage } from '../lib/i18n';
import { RequireAuth } from './RequireAuth';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, renderApp } from '../test/render';
import { mockDb, server } from '../test/server';
import { loginPath, safeReturnPath } from './session';

// The real guard, shell and sign-in screen around stand-in views: these tests are about the
// session, not about what the views show (which other tests cover and which is still moving).
const stub = (headingId: string, title: string) => <Page headingId={headingId} title={title} />;
const qaRoutes: RouteObject[] = [
  { path: '/login', element: <LoginPage /> },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          { index: true, element: stub('inbox-heading', 'Skrzynka') },
          { path: 'documents/:id', element: stub('document-heading', 'Dokument') },
          { path: 'failed', element: stub('failed-heading', 'Błędy') },
          { path: 'stats', element: stub('stats-heading', 'Statystyki') },
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
];

function renderQa(path: string, options: Parameters<typeof renderApp>[1] = {}) {
  return renderApp(path, { ...options, routes: qaRoutes });
}

/** Bodies of the login requests the server received. */
function recordLogins() {
  const bodies: Record<string, unknown>[] = [];
  server.events.on('request:start', ({ request }) => {
    if (request.method === 'POST' && new URL(request.url).pathname === '/api/auth/login') {
      void request
        .clone()
        .json()
        .then((body: Record<string, unknown>) => bodies.push(body));
    }
  });
  onTestFinished(() => {
    server.events.removeAllListeners();
  });
  return bodies;
}

const submit = (user: ReturnType<typeof renderApp>['user']) => user.click(screen.getByRole('button', { name: 'Zaloguj się' }));

async function openLogin(path = '/login') {
  const rendered = renderQa(path, { user: null });
  await findPageHeading('Zaloguj się');
  const email = screen.getByRole('textbox', { name: 'E-mail' });
  const password = screen.getByLabelText('Hasło');
  return { ...rendered, email, password };
}

describe('sign-in validation', () => {
  it.each(['a', 'a@', '@b.pl', 'a b@c.pl', 'a@b', 'a@@b.pl', 'a@b..pl', 'a@-b.pl', ',a@b.pl'])('refuses the e-mail %j without sending anything', async (value) => {
    const bodies = recordLogins();
    const { user, email, password } = await openLogin();
    await user.type(email, value);
    await user.type(password, 'demo');
    await submit(user);

    expect(email).toHaveAttribute('aria-invalid', 'true');
    expect(email).toHaveAccessibleDescription('Wpisz adres e-mail w postaci nazwa@firma.pl.');
    expect(bodies).toEqual([]);
  });

  it.each(['accounting@wektra.example', 'a.b+tag@firma.com.pl', "o'brien@firma.pl"])('lets %j through to the server', async (value) => {
    const bodies = recordLogins();
    const { user, email, password } = await openLogin();
    await user.type(email, value);
    await user.type(password, 'x');
    await submit(user);

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(email).not.toHaveAttribute('aria-invalid');
  });

  it('sends the e-mail without surrounding spaces, and the password exactly as typed', async () => {
    const bodies = recordLogins();
    const { user, email, password } = await openLogin();
    await user.type(email, '  accounting@wektra.example  ');
    await user.type(password, ' demo ');
    await submit(user);

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toEqual({ email: 'accounting@wektra.example', password: ' demo ' });
    // The padded password is not "demo": the server says so.
    expect(await within(screen.getByRole('alert')).findByText('Nieprawidłowy e-mail lub hasło.')).toBeInTheDocument();
  });

  it('whitespace-only e-mail counts as empty, whitespace-only password does not (a password may be spaces)', async () => {
    const bodies = recordLogins();
    const { user, email, password } = await openLogin();
    await user.type(email, '   ');
    await user.type(password, '   ');
    await submit(user);

    expect(email).toHaveAccessibleDescription('Wpisz adres e-mail.');
    expect(password).not.toHaveAttribute('aria-invalid');
    expect(bodies).toEqual([]);
  });

  it('limits the length of both fields and says how long they may be', async () => {
    const bodies = recordLogins();
    const { user, email, password } = await openLogin();
    await user.click(email);
    await user.paste(`${'a'.repeat(312)}@firma.pl`); // 321 characters
    await user.click(password);
    await user.paste('p'.repeat(257));
    await submit(user);

    expect(email).toHaveAccessibleDescription('Ten tekst jest za długi (najwyżej 320 znaków).');
    expect(password).toHaveAccessibleDescription('Ten tekst jest za długi (najwyżej 256 znaków).');
    expect(bodies).toEqual([]);
  });

  it('puts the focus on the first invalid field, and clears an error once the field is valid again', async () => {
    const { user, email, password } = await openLogin();
    await user.type(email, 'accounting@wektra.example');
    await submit(user);
    expect(document.activeElement).toBe(password);
    expect(password).toHaveAccessibleDescription('Wpisz hasło.');

    await user.type(password, 'demo');
    await waitFor(() => expect(password).not.toHaveAttribute('aria-invalid'));
  });

  it('Enter in a field submits the form', async () => {
    const { user, email, password, router } = await openLogin();
    await user.type(email, 'accounting@wektra.example');
    await user.type(password, 'demo{Enter}');

    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  it('both fields are named for password managers and screen readers', async () => {
    const { email, password } = await openLogin();
    expect(email).toHaveAttribute('autocomplete', 'username');
    expect(email).toHaveAttribute('type', 'email');
    expect(password).toHaveAttribute('autocomplete', 'current-password');
    expect(password).toHaveAttribute('type', 'password');
    expect(email).toHaveAttribute('aria-required', 'true');
    expect(password).toHaveAttribute('aria-required', 'true');
  });
});

describe('sign-in errors', () => {
  it('a second click while the first request is running does not send again', async () => {
    const bodies = recordLogins();
    server.use(
      http.post('*/api/auth/login', async () => {
        await delay(150);
        mockDb.signInAs(ADMIN);
        return HttpResponse.json(ADMIN);
      }),
    );
    const { user, email, password } = await openLogin();
    await user.type(email, 'admin@wektra.example');
    await user.type(password, 'demo');
    const button = screen.getByRole('button', { name: 'Zaloguj się' });
    await user.click(button);
    await user.click(screen.getByRole('button', { name: 'Logowanie…' }));
    await user.keyboard('{Enter}');

    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
    expect(bodies).toHaveLength(1);
  });

  it.each([
    ['a server error', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 })],
    ['a network failure', () => HttpResponse.error()],
    ['a proxy page instead of JSON', () => HttpResponse.text('<html>502</html>', { status: 502 })],
    ['a rejected origin', () => HttpResponse.json({ code: 'origin_not_allowed' }, { status: 403 })],
  ])('%s is announced in the alert region in words, and the form stays usable', async (_name, answer) => {
    server.use(http.post('*/api/auth/login', () => answer()));
    const { user, email, password } = await openLogin();
    await user.type(email, 'admin@wektra.example');
    await user.type(password, 'demo');
    await submit(user);

    const alert = screen.getByRole('alert');
    await waitFor(() => expect(alert.textContent.trim().length).toBeGreaterThan(10));
    expect(alert.textContent).not.toMatch(/internal_error|network_error|origin_not_allowed|ApiError|HTTP \d/);
    expect(screen.getByRole('button', { name: 'Zaloguj się' })).not.toHaveAttribute('aria-busy', 'true');
    expect(email).toHaveValue('admin@wektra.example');
    expect(password).toHaveValue('demo');
  });

  it('an error from the server is translated again when the language changes', async () => {
    const { user, email, password } = await openLogin();
    await user.type(email, 'admin@wektra.example');
    await user.type(password, 'wrong');
    await submit(user);
    expect(await within(screen.getByRole('alert')).findByText('Nieprawidłowy e-mail lub hasło.')).toBeInTheDocument();

    await act(() => changeLanguage('en'));

    expect(within(screen.getByRole('alert')).getByText('Wrong e-mail or password.')).toBeInTheDocument();
  });

  it('a successful sign-in after a failed one does not leave the error behind', async () => {
    const { user, email, password } = await openLogin();
    await user.type(email, 'admin@wektra.example');
    await user.type(password, 'wrong');
    await submit(user);
    await within(screen.getByRole('alert')).findByText('Nieprawidłowy e-mail lub hasło.');

    await user.clear(password);
    await user.type(password, 'demo');
    await submit(user);

    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
    expect(screen.queryByText('Nieprawidłowy e-mail lub hasło.')).not.toBeInTheDocument();
  });

  it('an upper-case e-mail still signs in (the e-mail is not case sensitive)', async () => {
    const { user, email, password } = await openLogin();
    await user.type(email, 'ACCOUNTING@WEKTRA.EXAMPLE');
    await user.type(password, 'demo');
    await submit(user);

    expect(await screen.findByRole('button', { name: 'Konto: Anna Nowak' })).toBeInTheDocument();
  });
});

describe('return paths', () => {
  it.each([
    ['', '/'],
    ['/', '/'],
    ['/documents/3f2c?tab=findings#field-totalGross', '/documents/3f2c?tab=findings#field-totalGross'],
    ['/stats?from=2026-11-01&to=2026-11-23', '/stats?from=2026-11-01&to=2026-11-23'],
    ['///evil.example', '/'],
    ['/\\/evil.example', '/'],
    ['javascript:alert(1)', '/'],
    ['data:text/html,x', '/'],
    ['evil.example/path', '/'],
    ['http://evil.example', '/'],
    ['/login', '/'],
    ['/login?next=/stats', '/'],
  ])('safeReturnPath(%j) is %j', (next, expected) => {
    expect(safeReturnPath(next)).toBe(expected);
  });

  // Browsers strip tabs and line breaks when they parse a URL, so "/\t/evil" (and
  // "/\n/evil") would be the protocol-relative "//evil": control characters are refused.
  it.each(['/\t/evil.example', '/\n/evil.example', '/\r/evil.example'])('control characters cannot smuggle a protocol-relative path (%j)', (next) => {
    expect(safeReturnPath(next)).toBe('/');
    expect(new URL(safeReturnPath(next), 'http://panel.local').origin).toBe('http://panel.local');
  });

  it('loginPath encodes everything that could break the query string', () => {
    const path = '/documents/a?b=c&d=e#f';
    const url = new URL(loginPath(path), 'http://panel.local');
    expect(url.searchParams.get('next')).toBe(path);
    expect([...url.searchParams.keys()]).toEqual(['next']);
    expect(url.hash).toBe('');
  });

  it('a deep link survives the whole round trip: guard, sign-in, original page with query and hash', async () => {
    const { user, router, email, password } = await (async () => {
      const rendered = renderQa('/documents/0b8c4aff-1755-571b-afbf-a413d22621a7?tab=findings#totals', { user: null });
      await findPageHeading('Zaloguj się');
      return { ...rendered, email: screen.getByRole('textbox', { name: 'E-mail' }), password: screen.getByLabelText('Hasło') };
    })();
    expect(router.state.location.search).toBe('?next=%2Fdocuments%2F0b8c4aff-1755-571b-afbf-a413d22621a7%3Ftab%3Dfindings%23totals');

    await user.type(email, 'admin@wektra.example');
    await user.type(password, 'demo');
    await submit(user);

    await waitFor(() => expect(router.state.location.pathname).toBe('/documents/0b8c4aff-1755-571b-afbf-a413d22621a7'));
    expect(router.state.location.search).toBe('?tab=findings');
    expect(router.state.location.hash).toBe('#totals');
  });

  it('an unsafe next is ignored after sign-in: the user lands in the inbox', async () => {
    const { user, router, email, password } = await openLogin('/login?next=%2F%2Fevil.example');
    await user.type(email, 'admin@wektra.example');
    await user.type(password, 'demo');
    await submit(user);

    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });
});

describe('route guard', () => {
  it.each(['/', '/failed', '/stats', '/documents/0b8c4aff-1755-571b-afbf-a413d22621a7', '/no/such/page'])('%s shows the sign-in screen without a session, never the page', async (path) => {
    const { router } = renderQa(path, { user: null });

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(new URLSearchParams(router.state.location.search).get('next')).toBe(path === '/' ? null : path);
    expect(screen.queryByRole('navigation', { name: 'Nawigacja główna' })).not.toBeInTheDocument();
  });

  it('the guard asks for the session once, not on every navigation', async () => {
    let probes = 0;
    server.use(
      http.get('*/api/auth/me', () => {
        probes += 1;
        return HttpResponse.json(ADMIN);
      }),
    );
    const { user } = renderQa('/', { user: ADMIN, primeSession: false });
    await findPageHeading('Skrzynka');
    await user.click(screen.getByRole('link', { name: /^Błędy/ }));
    await findPageHeading('Błędy');
    await user.click(screen.getByRole('link', { name: 'Statystyki' }));
    await findPageHeading('Statystyki');

    expect(probes).toBe(1);
  });

  it('an authenticated user on /login is sent on, to next when it is safe', async () => {
    const { router } = renderQa('/login?next=%2Ffailed');
    await findPageHeading('Błędy');
    expect(router.state.location.pathname).toBe('/failed');
  });

  it('a session check that fails with a network error shows the retry state, not the login form', async () => {
    server.use(http.get('*/api/auth/me', () => HttpResponse.error()));
    renderQa('/stats', { user: ADMIN, primeSession: false });

    expect(await screen.findByRole('heading', { name: 'Nie udało się sprawdzić sesji' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'E-mail' })).not.toBeInTheDocument();
  });
});

describe('sign-out', () => {
  async function signOutFrom(path: string, account: string, user = ACCOUNTING_REVIEWER) {
    const rendered = renderQa(path, { user });
    await findPageHeading(/Skrzynka|Błędy|Statystyki/);
    await rendered.user.click(screen.getByRole('button', { name: account }));
    await rendered.user.click(await screen.findByRole('menuitem', { name: 'Wyloguj się' }));
    await findPageHeading('Zaloguj się');
    return rendered;
  }

  it('ends the session, drops every cached query and shows the signed-out notice', async () => {
    const { queryClient, router } = await signOutFrom('/failed', 'Konto: Anna Nowak');

    expect(screen.getByRole('status')).toHaveTextContent('Wylogowano.');
    expect(mockDb.currentUser()).toBeNull();
    expect(queryClient.getQueryData(['auth', 'me'])).toBeNull();
    expect(queryClient.getQueryCache().getAll().filter((query) => query.queryKey[0] !== 'auth')).toEqual([]);
    expect(router.state.location.pathname).toBe('/login');
  });

  it('even when the server cannot be reached the panel signs out locally', async () => {
    server.use(http.post('*/api/auth/logout', () => HttpResponse.error()));
    const { queryClient } = await signOutFrom('/stats', 'Konto: Anna Nowak');

    expect(queryClient.getQueryData(['auth', 'me'])).toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeInTheDocument();
  });

  it('the page behind is gone: navigating back to it asks for the sign-in again', async () => {
    const { router } = await signOutFrom('/stats', 'Konto: Anna Nowak');
    await act(() => router.navigate('/stats'));

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(router.state.location.search).toBe('?next=%2Fstats');
  });

  it("the next person to sign in does not see the previous user's counts", async () => {
    const { user, router } = await signOutFrom('/', 'Konto: Tomasz Lewandowski', ADMIN);

    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'accounting@wektra.example');
    await user.type(screen.getByLabelText('Hasło'), 'demo');
    await submit(user);

    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    const nav = screen.getByRole('navigation', { name: 'Nawigacja główna' });
    // Admin: 4 to review. Accounting reviewer: 3. Never the admin's number.
    expect(await within(nav).findByRole('link', { name: 'Skrzynka (3 do sprawdzenia)' })).toBeInTheDocument();
    expect(within(nav).queryByRole('link', { name: 'Skrzynka (4 do sprawdzenia)' })).not.toBeInTheDocument();
  });
});

describe('the session ends under the user', () => {
  it('REST/GraphQL 401 keeps the whole current URL (path, query, hash) as the way back', async () => {
    const { router } = renderQa('/failed?page=2#top');
    await findPageHeading('Błędy');
    act(() => {
      notifySessionExpired();
    });

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(new URLSearchParams(router.state.location.search).get('next')).toBe('/failed?page=2#top');
    expect(screen.getByRole('status')).toHaveTextContent('Sesja wygasła');
  });

  it('a second expiry signal while already on the sign-in screen changes nothing', async () => {
    const { router } = renderQa('/stats');
    await findPageHeading('Statystyki');
    act(() => {
      notifySessionExpired();
      notifySessionExpired();
    });
    await findPageHeading('Zaloguj się');
    const location = router.state.location;
    act(() => {
      notifySessionExpired();
    });

    expect(router.state.location).toBe(location);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('after the expiry notice, signing in again returns to the page the user was on', async () => {
    const { user, router } = renderQa('/stats');
    await findPageHeading('Statystyki');
    act(() => {
      notifySessionExpired();
    });
    await findPageHeading('Zaloguj się');
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'admin@wektra.example');
    await user.type(screen.getByLabelText('Hasło'), 'demo');
    await submit(user);

    expect(await findPageHeading('Statystyki')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/stats');
    expect(screen.queryByText(/Sesja wygasła/)).not.toBeInTheDocument();
  });

  it('a WebSocket close with 4401 (JWT expired while the panel was open) shows the sign-in screen', async () => {
    const live = ws.link(/\/ws$/);
    server.use(
      live.addEventListener('connection', ({ client }) => {
        client.close(4401, 'not_authenticated');
      }),
    );
    const { router } = renderQa('/failed');

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(new URLSearchParams(router.state.location.search).get('next')).toBe('/failed');
    expect(screen.getByRole('status')).toHaveTextContent('Sesja wygasła');
  });

  it('a WebSocket that is refused for another reason (1006) does not log the user out', async () => {
    const live = ws.link(/\/ws$/);
    server.use(
      live.addEventListener('connection', ({ client }) => {
        client.close(1011, 'boom');
      }),
    );
    renderQa('/stats');
    await findPageHeading('Statystyki');
    await new Promise((resolve) => setTimeout(resolve, 150));

    expect(screen.getByRole('heading', { level: 1, name: 'Statystyki' })).toBeInTheDocument();
  });
});

describe('what the navigation shows per role', () => {
  it.each([
    ['admin', ADMIN, 'Konto: Tomasz Lewandowski', 'Administrator', 'Wszystkie działy'],
    ['reviewer', ACCOUNTING_REVIEWER, 'Konto: Anna Nowak', 'Weryfikator', 'Księgowość'],
  ])('%s: the same three destinations; the account menu shows role and department', async (_role, account, name, roleLabel, department) => {
    const { user } = renderQa('/', { user: account });
    await findPageHeading('Skrzynka');

    const nav = screen.getByRole('navigation', { name: 'Nawigacja główna' });
    expect(within(nav).getAllByRole('link').map((link) => link.getAttribute('href'))).toEqual(['/', '/failed', '/stats']);

    await user.click(screen.getByRole('button', { name }));
    const menu = await screen.findByRole('menu');
    expect(within(menu).getByText(roleLabel)).toBeInTheDocument();
    expect(within(menu).getByText(department)).toBeInTheDocument();
    expect(within(menu).getByText(account.email)).toBeInTheDocument();
  });

  it('role and department follow the language', async () => {
    await changeLanguage('en');
    const { user } = renderQa('/', { user: ACCOUNTING_REVIEWER });
    await findPageHeading('Skrzynka'); // the stand-in view is Polish only; the shell is not
    await user.click(screen.getByRole('button', { name: 'Account: Anna Nowak' }));
    const menu = await screen.findByRole('menu');

    expect(within(menu).getByText('Reviewer')).toBeInTheDocument();
    expect(within(menu).getByText('Accounting')).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Sign out' })).toBeInTheDocument();
  });
});
