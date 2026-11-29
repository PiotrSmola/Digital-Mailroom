import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { findPageHeading, renderApp } from './test/render';

describe('app shell', () => {
  it('renders the inbox in Polish by default', async () => {
    renderApp('/');

    expect(await findPageHeading('Skrzynka')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Przejdź do treści' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Systemowy' })).toBeChecked();
  });

  it.each([
    ['/failed', 'Błędy'],
    ['/stats', 'Statystyki'],
    ['/documents/0b8c4aff-1755-571b-afbf-a413d22621a7', 'Dokument'],
  ])('routes %s to its view', async (path, title) => {
    renderApp(path);

    expect(await findPageHeading(title)).toBeInTheDocument();
    expect(document.title).toBe(`${title} · Digital Mailroom`);
  });

  it('shows the not-found page for unknown paths', async () => {
    renderApp('/does-not-exist');

    expect(await findPageHeading('Nie znaleziono strony')).toBeInTheDocument();
  });

  it('has the UI kit catalogue in development', async () => {
    renderApp('/dev/kit');

    expect(await findPageHeading(/^Komponenty/)).toBeInTheDocument();
  });
});
