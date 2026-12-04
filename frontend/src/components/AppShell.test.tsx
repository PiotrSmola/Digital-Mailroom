import { act, screen, within } from '@testing-library/react';
import type { RouteObject } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import { RequireAuth } from '../auth/RequireAuth';
import { RouteErrorPage } from '../features/errors/RouteErrorPage';
import { changeLanguage } from '../lib/i18n';
import { ACCOUNTING_REVIEWER, findPageHeading, renderApp, type RenderAppResult } from '../test/render';
import { mockDb } from '../test/server';
import { FIXTURE_NEEDS_REVIEW } from '../test/fixtureCounts';
import { AppShell } from './AppShell';
import { PageHeading } from './PageHeading';

/** Presses Tab until `target` has focus (at most 20 times); fails otherwise. */
async function tabTo(user: RenderAppResult['user'], target: HTMLElement) {
  for (let i = 0; i < 20 && document.activeElement !== target; i++) await user.tab();
  expect(document.activeElement).toBe(target);
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(async () => {
  await changeLanguage('pl');
  window.localStorage.clear();
});

describe('skip link', () => {
  it('is the first focusable element and targets <main>', async () => {
    const { user } = renderApp();
    await findPageHeading('Skrzynka');

    await user.tab();

    const skip = screen.getByRole('link', { name: 'Przejdź do treści' });
    expect(document.activeElement).toBe(skip);
    const target = skip.getAttribute('href');
    expect(target).toMatch(/^#.+/);
    const main = screen.getByRole('main');
    expect(main.id).toBe(target?.slice(1));
    expect(main.tagName).toBe('MAIN');
  });

  it('is announced in the current language', async () => {
    await changeLanguage('en');
    renderApp();

    expect(await screen.findByRole('link', { name: 'Skip to content' })).toBeInTheDocument();
  });
});

describe('landmarks', () => {
  it('has a header, a named main navigation, exactly one main landmark and one h1', async () => {
    renderApp();
    await findPageHeading('Skrzynka');

    expect(screen.getAllByRole('main')).toHaveLength(1);
    expect(screen.getAllByRole('banner')).toHaveLength(1);
    expect(screen.getByRole('navigation', { name: 'Nawigacja główna' })).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });
});

describe('main navigation', () => {
  it('links the three views and marks the current one', async () => {
    renderApp('/failed');
    await findPageHeading('Błędy');
    const nav = screen.getByRole('navigation', { name: 'Nawigacja główna' });

    const inbox = within(nav).getByRole('link', { name: /^Skrzynka/ });
    const failed = within(nav).getByRole('link', { name: /^Błędy/ });
    const stats = within(nav).getByRole('link', { name: 'Statystyki' });
    expect(inbox).toHaveAttribute('href', '/');
    expect(failed).toHaveAttribute('href', '/failed');
    expect(stats).toHaveAttribute('href', '/stats');
    expect(failed).toHaveAttribute('aria-current', 'page');
    expect(inbox).not.toHaveAttribute('aria-current');
  });

  it('announces the counts of documents to review and failed documents', async () => {
    renderApp();
    const nav = screen.getByRole('navigation', { name: 'Nawigacja główna' });

    // Admin: every fixture in NEEDS_REVIEW, and two FAILED.
    expect(await within(nav).findByRole('link', { name: `Skrzynka (${String(FIXTURE_NEEDS_REVIEW)} do sprawdzenia)` })).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: 'Błędy (2 z błędem)' })).toBeInTheDocument();
  });

  it('counts only what a reviewer may see', async () => {
    renderApp('/', { user: ACCOUNTING_REVIEWER });
    const nav = screen.getByRole('navigation', { name: 'Nawigacja główna' });

    // 04, 06 and 10 need review in accounting; 14 is the admin's department-less upload.
    expect(await within(nav).findByRole('link', { name: 'Skrzynka (3 do sprawdzenia)' })).toBeInTheDocument();
    // Only 09 failed in accounting; 08 has no department and was uploaded by the admin.
    expect(within(nav).getByRole('link', { name: 'Błędy (1 z błędem)' })).toBeInTheDocument();
  });

  it('opens as a menu panel from the header and closes when a link is followed', async () => {
    const { user } = renderApp();
    await findPageHeading('Skrzynka');

    await user.click(screen.getByRole('button', { name: 'Otwórz menu' }));
    const dialog = await screen.findByRole('dialog', { name: 'Menu' });
    await user.click(within(dialog).getByRole('link', { name: 'Statystyki' }));

    const heading = await findPageHeading('Statystyki');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(document.activeElement).toBe(heading);
  });

  it('keeps the display settings in the menu panel', async () => {
    const { user } = renderApp();
    await findPageHeading('Skrzynka');

    await user.click(screen.getByRole('button', { name: 'Otwórz menu' }));
    const dialog = await screen.findByRole('dialog', { name: 'Menu' });

    expect(within(dialog).getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
    expect(within(dialog).getByRole('group', { name: 'Język' })).toBeInTheDocument();
  });
});

describe('user menu', () => {
  it('shows the user, their role and department, and signs out', async () => {
    const { user } = renderApp('/stats', { user: ACCOUNTING_REVIEWER });
    await findPageHeading('Statystyki');

    await user.click(screen.getByRole('button', { name: 'Konto: Anna Nowak' }));
    const menu = await screen.findByRole('menu');
    expect(within(menu).getByText('accounting@wektra.example')).toBeInTheDocument();
    expect(within(menu).getByText('Weryfikator')).toBeInTheDocument();
    expect(within(menu).getByText('Księgowość')).toBeInTheDocument();

    await user.click(within(menu).getByRole('menuitem', { name: 'Wyloguj się' }));

    expect(await findPageHeading('Zaloguj się')).toBeInTheDocument();
    expect(screen.getByText('Wylogowano.')).toBeInTheDocument();
    expect(mockDb.currentUser()).toBeNull();
  });

  it('says "all departments" for an admin', async () => {
    const { user } = renderApp();
    await findPageHeading('Skrzynka');

    await user.click(screen.getByRole('button', { name: 'Konto: Tomasz Lewandowski' }));

    const menu = await screen.findByRole('menu');
    expect(within(menu).getByText('Administrator')).toBeInTheDocument();
    expect(within(menu).getByText('Wszystkie działy')).toBeInTheDocument();
  });
});

describe('theme switcher', () => {
  it('is a named group with three options and system selected by default', async () => {
    renderApp();
    const group = await screen.findByRole('group', { name: 'Motyw' });

    const radios = within(group).getAllByRole('radio');
    expect(radios.map((radio) => radio.getAttribute('value'))).toEqual(['system', 'light', 'dark']);
    expect(within(group).getByRole('radio', { name: 'Systemowy' })).toBeChecked();
    expect(within(group).getByRole('radio', { name: 'Jasny' })).not.toBeChecked();
    expect(within(group).getByRole('radio', { name: 'Ciemny' })).not.toBeChecked();
  });

  it('can be operated with the keyboard only and exposes the selected state', async () => {
    const { user } = renderApp();
    await screen.findByRole('group', { name: 'Motyw' });

    await tabTo(user, screen.getByRole('radio', { name: 'Systemowy' }));

    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('radio', { name: 'Jasny' })).toBeChecked();
    expect(screen.getByRole('radio', { name: 'Systemowy' })).not.toBeChecked();
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(window.localStorage.getItem('dm.theme')).toBe('light');

    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('radio', { name: 'Ciemny' })).toBeChecked();
    expect(document.documentElement.dataset.theme).toBe('dark');
  });

  it('can be changed with the mouse and survives a remount', async () => {
    const first = renderApp();
    await first.user.click(await screen.findByRole('radio', { name: 'Ciemny' }));
    first.unmount();

    renderApp();

    expect(await screen.findByRole('radio', { name: 'Ciemny' })).toBeChecked();
  });
});

describe('language switcher', () => {
  it('is a named group with PL selected by default and full language names for screen readers', async () => {
    renderApp();
    const group = await screen.findByRole('group', { name: 'Język' });

    expect(within(group).getByRole('radio', { name: /^PL, polski$/ })).toBeChecked();
    expect(within(group).getByRole('radio', { name: /^EN, English$/ })).not.toBeChecked();
  });

  it('can be operated with the keyboard only', async () => {
    const { user } = renderApp();
    await screen.findByRole('group', { name: 'Język' });

    await tabTo(user, screen.getByRole('radio', { name: /^PL/ }));
    await user.keyboard('{ArrowRight}');

    expect(screen.getByRole('radio', { name: /^EN/ })).toBeChecked();
    expect(document.documentElement.lang).toBe('en');
    expect(window.localStorage.getItem('dm.language')).toBe('en');
    expect(await findPageHeading('Inbox')).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Language' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Theme' })).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument();
  });

  it('marks each option with its own language', async () => {
    renderApp();
    const english = await screen.findByRole('radio', { name: /^EN/ });

    expect(english.closest('label')).toHaveAttribute('lang', 'en');
  });

  it('both switchers sit inside one named settings group', async () => {
    renderApp();

    const settings = await screen.findByRole('group', { name: 'Ustawienia wyświetlania' });

    expect(within(settings).getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
    expect(within(settings).getByRole('group', { name: 'Język' })).toBeInTheDocument();
  });
});

describe('not found route', () => {
  it('renders the 404 page with a link back to the inbox', async () => {
    renderApp('/definitely/not/here');

    expect(await findPageHeading('Nie znaleziono strony')).toBeInTheDocument();
    const back = screen.getByRole('link', { name: 'Wróć do skrzynki' });
    expect(back).toHaveAttribute('href', '/');
    expect(screen.getByRole('main')).toContainElement(back);
  });

  it('keeps the shell (skip link and switchers) on the 404 page', async () => {
    renderApp('/nope');
    await findPageHeading('Nie znaleziono strony');

    expect(screen.getByRole('link', { name: 'Przejdź do treści' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
  });
});

describe('focus on navigation', () => {
  it('leaves focus alone on the initial load', async () => {
    renderApp();
    await findPageHeading('Skrzynka');

    expect(document.activeElement).toBe(document.body);
  });

  it('moves focus to the page heading after client-side navigation', async () => {
    const { user } = renderApp('/nope');
    await user.click(await screen.findByRole('link', { name: 'Wróć do skrzynki' }));

    const heading = await findPageHeading('Skrzynka');
    expect(document.activeElement).toBe(heading);
  });
});

/** The shell with custom pages, behind the session guard like the real routes. */
function shellRoutes(children: RouteObject[]): RouteObject[] {
  return [{ element: <RequireAuth />, children: [{ element: <AppShell />, errorElement: <RouteErrorPage standalone />, children }] }];
}

describe('route errors', () => {
  function Broken(): never {
    throw new Error('render failure');
  }

  it('shows a translated error page inside the shell instead of the router default', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    renderApp('/', {
      routes: shellRoutes([{ errorElement: <RouteErrorPage />, children: [{ index: true, element: <Broken /> }] }]),
    });

    expect(await findPageHeading('Coś poszło nie tak')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Odśwież stronę' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
  });
});

describe('focus management details', () => {
  it('does not move focus when only the query string or hash changes', async () => {
    const { router } = renderApp('/');
    await findPageHeading('Skrzynka');

    await act(() => router.navigate('/?page=2#top'));

    expect(document.activeElement).toBe(document.body);
  });

  it('moves focus to the page heading on every path change, also after the user focused elsewhere', async () => {
    const { router, user } = renderApp('/');
    await findPageHeading('Skrzynka');
    const pageHeading = () => screen.getByRole('heading', { level: 1 });

    await act(() => router.navigate('/a'));
    expect(document.activeElement).toBe(pageHeading());

    await user.click(screen.getByRole('radio', { name: 'Ciemny' }));
    expect(document.activeElement).not.toBe(pageHeading());

    await act(() => router.navigate('/b'));
    expect(document.activeElement).toBe(pageHeading());
  });

  describe('heading target', () => {
    function renderCustom(initial: string) {
      return renderApp(initial, {
        routes: shellRoutes([
          { index: true, element: <PageHeading id="home-heading">Home</PageHeading> },
          { path: 'page', element: <PageHeading id="page-heading">Page</PageHeading> },
          { path: 'plain', element: <h1>Plain heading</h1> },
          { path: 'headless', element: <p>No heading at all</p> },
        ]),
      }).router;
    }

    it('focuses the h1 that PageHeading rendered', async () => {
      const router = renderCustom('/');
      await findPageHeading('Home');

      await act(() => router.navigate('/page'));

      const heading = screen.getByRole('heading', { level: 1, name: 'Page' });
      expect(heading).toHaveAttribute('tabindex', '-1');
      expect(document.activeElement).toBe(heading);
    });

    it('does not focus the heading on the initial load, even when it starts on a view', async () => {
      renderCustom('/page');
      await findPageHeading('Page');

      expect(document.activeElement).toBe(document.body);
    });

    it('does not pull focus back to the heading on query or hash changes', async () => {
      const router = renderCustom('/');
      await findPageHeading('Home');
      await act(() => router.navigate('/page'));
      screen.getByRole('radio', { name: 'Ciemny' }).focus();
      const radio = document.activeElement;
      expect(radio).not.toBe(screen.getByRole('heading', { level: 1 }));

      await act(() => router.navigate('/page?tab=2'));
      await act(() => router.navigate('/page?tab=2#section'));

      expect(document.activeElement).toBe(radio);
    });

    it('falls back to <main> when the view has an h1 that is not focusable', async () => {
      const router = renderCustom('/');
      await findPageHeading('Home');

      await act(() => router.navigate('/plain'));

      expect(document.activeElement).toBe(screen.getByRole('main'));
    });

    it('falls back to <main> when the view has no heading at all', async () => {
      const router = renderCustom('/');
      await findPageHeading('Home');

      await act(() => router.navigate('/headless'));

      expect(document.activeElement).toBe(screen.getByRole('main'));
    });

    it('ignores a focusable h1 outside <main>', async () => {
      const router = renderCustom('/');
      await findPageHeading('Home');
      const outside = document.createElement('h1');
      outside.tabIndex = -1;
      outside.textContent = 'Outside';
      document.body.append(outside);
      onTestFinished(() => {
        outside.remove();
      });

      await act(() => router.navigate('/headless'));

      expect(document.activeElement).toBe(screen.getByRole('main'));
    });
  });

  it('keeps <main> programmatically focusable but not in the tab order', async () => {
    renderApp();

    expect(await screen.findByRole('main')).toHaveAttribute('tabindex', '-1');
  });
});

describe('scroll restoration', () => {
  it('scrolls to the top after navigation', async () => {
    const scrollTo = vi.spyOn(window, 'scrollTo');
    const { router } = renderApp('/');
    await findPageHeading('Skrzynka');
    scrollTo.mockClear();

    await act(() => router.navigate('/elsewhere'));

    expect(scrollTo).toHaveBeenCalledWith(0, 0);
  });
});

describe('forced-colours styling of the checked segment', () => {
  it('applies the system Highlight colours to the checked option only', async () => {
    renderApp();
    const theme = await screen.findByRole('group', { name: 'Motyw' });

    const labelOf = (name: string) => {
      const label = within(theme).getByRole('radio', { name }).closest('label');
      if (!label) throw new Error(`no label for ${name}`);
      return label;
    };
    const checked = labelOf('Systemowy');
    expect(checked.className).toContain('forced-colors:bg-[Highlight]');
    expect(checked.className).toContain('forced-colors:text-[HighlightText]');
    expect(checked.className).toContain('forced-colors:forced-color-adjust-none');
    expect(labelOf('Jasny').className).not.toContain('forced-colors:');
  });
});

describe('document title', () => {
  it('uses the translated application name, which follows the language', async () => {
    renderApp();
    await findPageHeading('Skrzynka');
    expect(document.title).toBe('Skrzynka · Digital Mailroom');

    await act(() => changeLanguage('en'));
    await findPageHeading('Inbox');
    expect(document.title).toBe('Inbox · Digital Mailroom');
  });
});

describe('language switcher persistence', () => {
  it('stores nothing until the user picks a language, then stores the pick', async () => {
    const { user } = renderApp();
    await findPageHeading('Skrzynka');
    expect(window.localStorage.getItem('dm.language')).toBeNull();

    await user.click(screen.getByRole('radio', { name: /^EN/ }));

    expect(window.localStorage.getItem('dm.language')).toBe('en');
    expect(document.documentElement.lang).toBe('en');
    expect(screen.getByRole('radio', { name: /^EN/ })).toBeChecked();
  });
});
