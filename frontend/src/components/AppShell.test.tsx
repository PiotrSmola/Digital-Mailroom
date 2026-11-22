import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { RouteErrorPage } from '../features/errors/RouteErrorPage';
import { changeLanguage } from '../lib/i18n';
import { setThemePreference } from '../lib/theme';
import { routes } from '../routes';
import { AppShell } from './AppShell';
import { PageHeading } from './PageHeading';

function renderAt(path = '/') {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  return render(<RouterProvider router={router} />);
}

beforeEach(() => {
  window.localStorage.clear();
  setThemePreference('system');
});

afterEach(async () => {
  await changeLanguage('pl');
  window.localStorage.clear();
  setThemePreference('system');
});

describe('skip link', () => {
  it('is the first focusable element and targets <main>', async () => {
    const user = userEvent.setup();
    renderAt();
    await screen.findByRole('heading', { level: 1 });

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
    renderAt();

    expect(await screen.findByRole('link', { name: 'Skip to content' })).toBeInTheDocument();
  });
});

describe('landmarks', () => {
  it('has a header landmark and exactly one main landmark and one h1', async () => {
    renderAt();
    await screen.findByRole('heading', { level: 1 });

    expect(screen.getAllByRole('main')).toHaveLength(1);
    expect(screen.getAllByRole('banner').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });
});

describe('theme switcher', () => {
  it('is a named group with three options and system selected by default', async () => {
    renderAt();
    const group = await screen.findByRole('group', { name: 'Motyw' });

    const radios = within(group).getAllByRole('radio');
    expect(radios.map((radio) => radio.getAttribute('value'))).toEqual([
      'system',
      'light',
      'dark',
    ]);
    expect(within(group).getByRole('radio', { name: 'Systemowy' })).toBeChecked();
    expect(within(group).getByRole('radio', { name: 'Jasny' })).not.toBeChecked();
    expect(within(group).getByRole('radio', { name: 'Ciemny' })).not.toBeChecked();
  });

  it('can be operated with the keyboard only and exposes the selected state', async () => {
    const user = userEvent.setup();
    renderAt();
    await screen.findByRole('group', { name: 'Motyw' });

    // Skip link, brand link, then the checked theme radio.
    await user.tab();
    await user.tab();
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'Systemowy' }));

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
    const user = userEvent.setup();
    const first = renderAt();
    await user.click(await screen.findByRole('radio', { name: 'Ciemny' }));
    first.unmount();

    renderAt();

    expect(await screen.findByRole('radio', { name: 'Ciemny' })).toBeChecked();
  });
});

describe('language switcher', () => {
  it('is a named group with PL selected by default and full language names for screen readers', async () => {
    renderAt();
    const group = await screen.findByRole('group', { name: 'Język' });

    expect(within(group).getByRole('radio', { name: /^PL, polski$/ })).toBeChecked();
    expect(within(group).getByRole('radio', { name: /^EN, English$/ })).not.toBeChecked();
  });

  it('can be operated with the keyboard only', async () => {
    const user = userEvent.setup();
    renderAt();
    await screen.findByRole('group', { name: 'Język' });

    // Skip link, brand link, theme radio, language radio.
    for (let i = 0; i < 4; i++) await user.tab();
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: /^PL/ }));

    await user.keyboard('{ArrowRight}');

    expect(screen.getByRole('radio', { name: /^EN/ })).toBeChecked();
    expect(document.documentElement.lang).toBe('en');
    expect(window.localStorage.getItem('dm.language')).toBe('en');
    expect(await screen.findByRole('heading', { level: 1, name: 'Inbox' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Language' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Theme' })).toBeInTheDocument();
  });

  it('marks each option with its own language', async () => {
    renderAt();
    const english = await screen.findByRole('radio', { name: /^EN/ });

    expect(english.closest('label')).toHaveAttribute('lang', 'en');
  });

  it('both switchers sit inside one named settings group', async () => {
    renderAt();

    const settings = await screen.findByRole('group', { name: 'Ustawienia wyświetlania' });

    expect(within(settings).getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
    expect(within(settings).getByRole('group', { name: 'Język' })).toBeInTheDocument();
  });
});

describe('not found route', () => {
  it('renders the 404 page with a link back to the inbox', async () => {
    renderAt('/definitely/not/here');

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Nie znaleziono strony' }),
    ).toBeInTheDocument();
    const back = screen.getByRole('link', { name: 'Wróć do skrzynki' });
    expect(back).toHaveAttribute('href', '/');
    expect(screen.getByRole('main')).toContainElement(back);
  });

  it('keeps the shell (skip link and switchers) on the 404 page', async () => {
    renderAt('/nope');
    await screen.findByRole('heading', { level: 1 });

    expect(screen.getByRole('link', { name: 'Przejdź do treści' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
  });
});

describe('focus on navigation', () => {
  it('leaves focus alone on the initial load', async () => {
    renderAt();
    await screen.findByRole('heading', { level: 1 });

    expect(document.activeElement).toBe(document.body);
  });

  it('moves focus to the page heading after client-side navigation', async () => {
    const user = userEvent.setup();
    renderAt('/nope');
    await user.click(await screen.findByRole('link', { name: 'Wróć do skrzynki' }));

    const heading = await screen.findByRole('heading', { level: 1, name: 'Skrzynka' });
    expect(document.activeElement).toBe(heading);
  });
});

describe('route errors', () => {
  function Broken(): never {
    throw new Error('render failure');
  }

  it('shows a translated error page inside the shell instead of the router default', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const router = createMemoryRouter([
      {
        element: <AppShell />,
        errorElement: <RouteErrorPage standalone />,
        children: [{ errorElement: <RouteErrorPage />, children: [{ index: true, element: <Broken /> }] }],
      },
    ]);
    render(<RouterProvider router={router} />);

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Coś poszło nie tak' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Odśwież stronę' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Motyw' })).toBeInTheDocument();
  });
});

describe('focus management details', () => {
  it('does not move focus when only the query string or hash changes', async () => {
    const router = createMemoryRouter(routes, { initialEntries: ['/'] });
    render(<RouterProvider router={router} />);
    await screen.findByRole('heading', { level: 1 });

    await act(() => router.navigate('/?page=2#top'));

    expect(document.activeElement).toBe(document.body);
  });

  it('moves focus to the page heading on every path change, also after the user focused elsewhere', async () => {
    const user = userEvent.setup();
    const router = createMemoryRouter(routes, { initialEntries: ['/'] });
    render(<RouterProvider router={router} />);
    await screen.findByRole('heading', { level: 1 });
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
      const router = createMemoryRouter(
        [
          {
            element: <AppShell />,
            children: [
              { index: true, element: <PageHeading id="home-heading">Home</PageHeading> },
              { path: 'page', element: <PageHeading id="page-heading">Page</PageHeading> },
              { path: 'plain', element: <h1>Plain heading</h1> },
              { path: 'headless', element: <p>No heading at all</p> },
            ],
          },
        ],
        { initialEntries: [initial] },
      );
      render(<RouterProvider router={router} />);
      return router;
    }

    it('focuses the h1 that PageHeading rendered', async () => {
      const router = renderCustom('/');
      await screen.findByRole('heading', { level: 1, name: 'Home' });

      await act(() => router.navigate('/page'));

      const heading = screen.getByRole('heading', { level: 1, name: 'Page' });
      expect(heading).toHaveAttribute('tabindex', '-1');
      expect(document.activeElement).toBe(heading);
    });

    it('does not focus the heading on the initial load, even when it starts on a view', async () => {
      renderCustom('/page');
      await screen.findByRole('heading', { level: 1, name: 'Page' });

      expect(document.activeElement).toBe(document.body);
    });

    it('does not pull focus back to the heading on query or hash changes', async () => {
      const user = userEvent.setup();
      const router = renderCustom('/');
      await screen.findByRole('heading', { level: 1, name: 'Home' });
      await act(() => router.navigate('/page'));
      await user.click(screen.getByRole('radio', { name: 'Ciemny' }));
      const radio = document.activeElement;
      expect(radio).not.toBe(screen.getByRole('heading', { level: 1 }));

      await act(() => router.navigate('/page?tab=2'));
      await act(() => router.navigate('/page?tab=2#section'));

      expect(document.activeElement).toBe(radio);
    });

    it('falls back to <main> when the view has an h1 that is not focusable', async () => {
      const router = renderCustom('/');
      await screen.findByRole('heading', { level: 1, name: 'Home' });

      await act(() => router.navigate('/plain'));

      expect(document.activeElement).toBe(screen.getByRole('main'));
    });

    it('falls back to <main> when the view has no heading at all', async () => {
      const router = renderCustom('/');
      await screen.findByRole('heading', { level: 1, name: 'Home' });

      await act(() => router.navigate('/headless'));

      expect(document.activeElement).toBe(screen.getByRole('main'));
    });

    it('ignores a focusable h1 outside <main>', async () => {
      const router = renderCustom('/');
      await screen.findByRole('heading', { level: 1, name: 'Home' });
      const outside = document.createElement('h1');
      outside.tabIndex = -1;
      outside.textContent = 'Outside';
      document.body.append(outside);

      await act(() => router.navigate('/headless'));

      expect(document.activeElement).toBe(screen.getByRole('main'));
      outside.remove();
    });
  });

  it('keeps <main> programmatically focusable but not in the tab order', async () => {
    renderAt();

    expect(await screen.findByRole('main')).toHaveAttribute('tabindex', '-1');
  });
});

describe('scroll restoration', () => {
  it('scrolls to the top after navigation', async () => {
    const scrollTo = vi.spyOn(window, 'scrollTo');
    const router = createMemoryRouter(routes, { initialEntries: ['/'] });
    render(<RouterProvider router={router} />);
    await screen.findByRole('heading', { level: 1 });
    scrollTo.mockClear();

    await act(() => router.navigate('/elsewhere'));

    expect(scrollTo).toHaveBeenCalledWith(0, 0);
  });
});

describe('forced-colours styling of the checked segment', () => {
  it('applies the system Highlight colours to the checked option only', async () => {
    renderAt();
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
    renderAt();
    await screen.findByRole('heading', { level: 1, name: 'Skrzynka' });
    expect(document.title).toBe('Skrzynka · Digital Mailroom');

    await act(() => changeLanguage('en'));
    await screen.findByRole('heading', { level: 1, name: 'Inbox' });
    expect(document.title).toBe('Inbox · Digital Mailroom');
  });
});

describe('language switcher persistence', () => {
  it('stores nothing until the user picks a language, then stores the pick', async () => {
    const user = userEvent.setup();
    renderAt();
    await screen.findByRole('heading', { level: 1 });
    expect(window.localStorage.getItem('dm.language')).toBeNull();

    await user.click(screen.getByRole('radio', { name: /^EN/ }));

    expect(window.localStorage.getItem('dm.language')).toBe('en');
    expect(document.documentElement.lang).toBe('en');
    expect(screen.getByRole('radio', { name: /^EN/ })).toBeChecked();
  });
});
