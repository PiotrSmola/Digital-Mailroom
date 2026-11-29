import { act, render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, type RouteObject } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { RequireAuth } from '../../auth/RequireAuth';
import { AppShell } from '../../components/AppShell';
import { changeLanguage } from '../../lib/i18n';
import { routes } from '../../routes';
import { findPageHeading, renderApp } from '../../test/render';
import { RouteErrorPage } from './RouteErrorPage';

function Broken(): never {
  throw new Error('render failure');
}

let consoleError: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
});

function shell(children: RouteObject[]): RouteObject[] {
  return [
    {
      element: <RequireAuth />,
      children: [{ element: <AppShell />, errorElement: <RouteErrorPage standalone />, children }],
    },
  ];
}

describe('RouteErrorPage inside the shell', () => {
  function renderBrokenPage() {
    return renderApp('/', {
      routes: shell([{ errorElement: <RouteErrorPage />, children: [{ index: true, element: <Broken /> }] }]),
    });
  }

  it('keeps the header, skip link and a single <main> landmark', async () => {
    renderBrokenPage();

    expect(await findPageHeading('Coś poszło nie tak')).toBeInTheDocument();
    expect(screen.getAllByRole('main')).toHaveLength(1);
    expect(screen.getByRole('banner')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Przejdź do treści' })).toBeInTheDocument();
  });

  it('is a labelled region, not a live alert, and does not expose the technical message', async () => {
    renderBrokenPage();

    // No role=alert: a live region around buttons and links is announced twice (the
    // heading also receives focus on navigation). The section is labelled by its heading.
    const heading = await findPageHeading('Coś poszło nie tak');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(heading.closest('section')).toHaveAttribute('aria-labelledby', heading.id);
    expect(screen.queryByText(/render failure/)).not.toBeInTheDocument();
  });

  it('gives the reload button a transparent border so it keeps an outline in forced colours', async () => {
    renderBrokenPage();

    const button = await screen.findByRole('button', { name: 'Odśwież stronę' });

    expect(button).toHaveClass('border', 'border-transparent');
  });

  it('focuses the error heading after navigating to a view that fails', async () => {
    const { router } = renderApp('/', {
      routes: shell([
        { index: true, element: <p>start</p> },
        { path: 'boom', element: <Broken />, errorElement: <RouteErrorPage /> },
      ]),
    });
    await screen.findByText('start');

    await act(() => router.navigate('/boom'));

    const heading = await findPageHeading('Coś poszło nie tak');
    expect(document.activeElement).toBe(heading);
  });

  it('logs the underlying error for developers', async () => {
    renderBrokenPage();
    await screen.findByRole('heading', { level: 1 });

    expect(consoleError).toHaveBeenCalledWith(expect.objectContaining({ message: 'render failure' }));
  });

  it('sets a translated document title', async () => {
    renderBrokenPage();
    await screen.findByRole('heading', { level: 1 });

    expect(document.title).toBe('Coś poszło nie tak · Digital Mailroom');
  });

  it('is translated to English', async () => {
    await changeLanguage('en');
    renderBrokenPage();

    expect(await findPageHeading('Something went wrong')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload the page' })).toBeInTheDocument();
    expect(document.title).toBe('Something went wrong · Digital Mailroom');
  });

  it('offers a full reload and a full-page link home', async () => {
    const reload = vi.fn();
    vi.stubGlobal('location', { reload, origin: window.location.origin, protocol: 'http:', host: window.location.host });
    const { user } = renderBrokenPage();

    await user.click(await screen.findByRole('button', { name: 'Odśwież stronę' }));
    expect(reload).toHaveBeenCalledOnce();

    const home = screen.getByRole('link', { name: 'Wróć do skrzynki' });
    expect(home).toHaveAttribute('href', '/');
    vi.unstubAllGlobals();
  });
});

describe('RouteErrorPage when the shell itself fails', () => {
  it('renders its own <main> with the skip-link target id', async () => {
    function BrokenShell(): never {
      throw new Error('shell failure');
    }
    const router = createMemoryRouter([{ element: <BrokenShell />, errorElement: <RouteErrorPage standalone />, children: [] }]);
    render(<RouterProvider router={router} />);

    const main = await screen.findByRole('main');
    expect(main).toHaveAttribute('id', 'main-content');
    expect(screen.getByRole('heading', { level: 1, name: 'Coś poszło nie tak' })).toBeVisible();
  });
});

describe('route table', () => {
  // `standalone` makes the page render its own <main>: right only for the levels above
  // the shell. Swapped, a page error would nest a second <main> and a shell error would
  // lose it.
  function standaloneOf(element: unknown): unknown {
    return (element as { props: { standalone?: boolean } }).props.standalone;
  }

  it('uses the standalone error page above the shell and the in-shell one for pages', () => {
    const login = routes.find((route) => route.path === '/login');
    const guard = routes.find((route) => route.path === undefined);
    const shellRoute = guard?.children?.[0];
    const pages = shellRoute?.children?.[0];

    expect(standaloneOf(login?.errorElement)).toBe(true);
    expect(standaloneOf(guard?.errorElement)).toBe(true);
    expect(standaloneOf(shellRoute?.errorElement)).toBe(true);
    expect(pages?.errorElement).toBeDefined();
    expect(standaloneOf(pages?.errorElement)).toBeFalsy();
  });
});
