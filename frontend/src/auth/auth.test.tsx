// Sign-in, the route guard, return paths, sign-out and session expiry, end to end over
// the mock API.
import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { notifySessionExpired } from '../api/session';
import { changeLanguage } from '../lib/i18n';
import { ACCOUNTING_REVIEWER, findPageHeading, renderApp } from '../test/render';
import { mockDb } from '../test/server';
import { loginPath, safeReturnPath } from './session';

describe('route guard', () => {
  it('without a session shows the sign-in screen with the requested page as return path', async () => {
    const { router } = renderApp('/failed?page=2', { user: null });

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Ffailed%3Fpage%3D2');
    expect(document.title).toBe('Zaloguj się · Digital Mailroom');
  });

  it('asks the server for the session on start and opens the page when the cookie is valid', async () => {
    renderApp('/stats', { user: ACCOUNTING_REVIEWER, primeSession: false });

    expect(screen.getByRole('status')).toHaveTextContent('Sprawdzanie sesji…');
    expect(await findPageHeading('Statystyki')).toBeInTheDocument();
  });

  it('shows the failure of the session check with a way to retry', async () => {
    const { user } = renderApp('/', { user: ACCOUNTING_REVIEWER, primeSession: false });
    const { http, HttpResponse } = await import('msw');
    const { server } = await import('../test/server');
    server.use(http.get('*/api/auth/me', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }));

    expect(await screen.findByRole('heading', { name: 'Nie udało się sprawdzić sesji' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));
    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
  });
});

describe('sign-in form', () => {
  it('validates before sending, with errors tied to the fields', async () => {
    const { user } = renderApp('/login', { user: null });
    await findPageHeading('Zaloguj się');

    await user.click(screen.getByRole('button', { name: 'Zaloguj się' }));

    const email = screen.getByRole('textbox', { name: 'E-mail' });
    expect(email).toHaveAttribute('aria-invalid', 'true');
    expect(email).toHaveAccessibleDescription('Wpisz adres e-mail.');
    expect(screen.getByLabelText('Hasło')).toHaveAccessibleDescription('Wpisz hasło.');
    expect(document.activeElement).toBe(email);

    await user.type(email, 'not-an-address');
    await user.click(screen.getByRole('button', { name: 'Zaloguj się' }));
    expect(email).toHaveAccessibleDescription('Wpisz adres e-mail w postaci nazwa@firma.pl.');
  });

  it('says when the e-mail or password is wrong, without saying which', async () => {
    const { user } = renderApp('/login', { user: null });
    await findPageHeading('Zaloguj się');

    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'admin@wektra.example');
    await user.type(screen.getByLabelText('Hasło'), 'wrong');
    await user.click(screen.getByRole('button', { name: 'Zaloguj się' }));

    expect(await within(screen.getByRole('alert')).findByText('Nieprawidłowy e-mail lub hasło.')).toBeInTheDocument();
  });

  it('signs in and continues to the return path', async () => {
    const { user, router } = renderApp('/login?next=%2Ffailed', { user: null });
    await findPageHeading('Zaloguj się');

    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'accounting@wektra.example');
    await user.type(screen.getByLabelText('Hasło'), 'demo');
    await user.click(screen.getByRole('button', { name: 'Zaloguj się' }));

    expect(await findPageHeading('Błędy')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/failed');
    expect(screen.getByRole('button', { name: 'Konto: Anna Nowak' })).toBeInTheDocument();
  });

  it('is translated, including the errors already shown', async () => {
    const { user } = renderApp('/login', { user: null });
    await findPageHeading('Zaloguj się');
    await user.click(screen.getByRole('button', { name: 'Zaloguj się' }));

    await act(() => changeLanguage('en'));

    expect(await findPageHeading('Sign in')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'E-mail' })).toHaveAccessibleDescription('Enter your e-mail address.');
    expect(screen.getByRole('group', { name: 'Language' })).toBeInTheDocument();
  });

  it('sends a signed-in user on to the app', async () => {
    renderApp('/login?next=%2Fstats');

    expect(await findPageHeading('Statystyki')).toBeInTheDocument();
  });
});

describe('session end', () => {
  it('a 401 anywhere shows the sign-in screen with a notice and the current page as return path', async () => {
    const { router } = renderApp('/stats');
    await findPageHeading('Statystyki');

    act(() => {
      notifySessionExpired();
    });

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Sesja wygasła. Zaloguj się ponownie, aby wrócić do pracy.');
    expect(router.state.location.search).toBe('?next=%2Fstats');
  });

  it('a real 401 from the API (cookie gone) ends the session', async () => {
    const { queryClient } = renderApp('/');
    await findPageHeading('Skrzynka');

    mockDb.logout();
    await act(() => queryClient.invalidateQueries({ queryKey: ['documents'] }));

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeInTheDocument();
    });
  });
});

describe('return paths', () => {
  it.each([
    [null, '/'],
    ['/failed', '/failed'],
    ['/documents/1?tab=data#x', '/documents/1?tab=data#x'],
    ['//evil.example', '/'],
    ['https://evil.example', '/'],
    ['/\\evil.example', '/'],
    ['/login?next=/x', '/'],
  ])('next=%s goes to %s', (next, expected) => {
    expect(safeReturnPath(next)).toBe(expected);
  });

  it('builds the sign-in URL', () => {
    expect(loginPath('/')).toBe('/login');
    expect(loginPath('/stats')).toBe('/login?next=%2Fstats');
  });
});
