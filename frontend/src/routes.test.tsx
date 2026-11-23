import { render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { describe, expect, it } from 'vitest';

import { routes } from './routes';

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  return render(<RouterProvider router={router} />);
}

describe('app shell', () => {
  it('renders the inbox with its empty state in Polish by default', async () => {
    renderAt('/');

    expect(await screen.findByRole('heading', { level: 1, name: 'Skrzynka' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Brak dokumentów' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Przejdź do treści' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Systemowy' })).toBeChecked();
  });

  it('shows the not-found page for unknown paths', async () => {
    renderAt('/does-not-exist');

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Nie znaleziono strony' }),
    ).toBeInTheDocument();
  });
});
