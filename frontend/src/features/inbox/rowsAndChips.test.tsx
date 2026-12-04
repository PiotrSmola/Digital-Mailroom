// Inbox rows of every type (who a document is from and its reference, by type), the
// review chips ("my reviews", "overdue") and how they work with the status tabs, and the
// assignment line, shown only while the review is pending.
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, onTestFinished, vi } from 'vitest';

import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, renderApp } from '../../test/render';
import { mockDb } from '../../test/server';
import { TABLE_MEDIA_QUERY } from './InboxPage';

const RULE_FAILED_PDF = '0b8c4aff-1755-571b-afbf-a413d22621a7';

function wideScreen() {
  const original = Object.getOwnPropertyDescriptor(window, 'matchMedia');
  onTestFinished(() => {
    if (original) Object.defineProperty(window, 'matchMedia', original);
  });
  window.matchMedia = vi.fn(
    (query: string) =>
      ({
        matches: query === TABLE_MEDIA_QUERY,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(() => false),
      }),
  );
}

const tab = (name: RegExp) => within(screen.getByRole('group', { name: 'Status dokumentów' })).getByRole('button', { name });
const chip = (name: string) => within(screen.getByRole('group', { name: 'Kolejka weryfikacji' })).getByRole('button', { name });

describe('inbox rows by document type', () => {
  it('says who sent an e-mail and its subject, and who filed a trainee request with their number', async () => {
    wideScreen();
    renderApp('/');
    const table = await screen.findByRole('table');
    expect(within(table).getByRole('columnheader', { name: 'Nadawca / kontrahent' })).toBeInTheDocument();

    const email = within(table).getByRole('row', { name: /customer_email-eml-0002\.eml/ });
    const emailCells = within(email).getAllByRole('cell');
    expect(emailCells[2]).toHaveTextContent('Nadawca: joanna.jankowska@mail');
    expect(emailCells[2]).toHaveTextContent('Temat: Podwójne obciążenie karty');
    expect(emailCells[2]).not.toHaveTextContent('Nr');

    const trainee = within(table).getByRole('row', { name: /trainee_request-pdf-0002\.pdf/ });
    const traineeCells = within(trainee).getAllByRole('cell');
    expect(traineeCells[2]).toHaveTextContent('Kursant: Justyna Majewska');
    expect(traineeCells[2]).toHaveTextContent('Nr kursanta K205418');

    const invoice = within(table).getByRole('row', { name: /invoice-pdf-0002\.pdf/ });
    expect(within(invoice).getAllByRole('cell')[2]).toHaveTextContent('Sprzedawca: Biuro Kosiec sp. z o.o.Nr 150/09/26');
  });

  it('the visible text stays short: the role is for screen readers only', async () => {
    renderApp('/');
    const link = await screen.findByRole('link', { name: 'customer_email-eml-0002.eml' });
    const card = link.closest('li') as HTMLElement;
    const role = within(card).getByText('Nadawca:', { exact: false, selector: '.sr-only' });
    expect(role).toHaveClass('sr-only');
    expect(card).toHaveTextContent('Podwójne obciążenie karty');
  });
});

describe('the assignment line', () => {
  it('shows who handles a pending review and by when, and nothing once it is decided', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ACCOUNTING_REVIEWER.id, dueOn: '2020-01-02' });
    renderApp('/');
    const link = await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' });
    const card = () => screen.getByRole('link', { name: 'invoice-pdf-0002.pdf' }).closest('li') as HTMLElement;
    expect(card()).toHaveTextContent('Prowadzi Anna Nowak');
    expect(card()).toHaveTextContent('Po terminie');
    expect(link).toBeInTheDocument();

    const document = mockDb.find(RULE_FAILED_PDF);
    mockDb.reject(ADMIN, RULE_FAILED_PDF, { version: document?.version ?? 0, reason: 'illegible' });
    await waitFor(() => {
      expect(card()).toHaveTextContent('Odrzucony');
    });
    expect(card()).not.toHaveTextContent('Prowadzi Anna Nowak');
    expect(card()).not.toHaveTextContent('Po terminie');
  });
});

describe('review chips', () => {
  it('are toggle chips inside the filters, with a check when on', async () => {
    const { user, router } = renderApp('/');
    await findPageHeading('Skrzynka');
    expect(chip('Moje sprawy')).toHaveAttribute('aria-pressed', 'false');
    expect(within(chip('Moje sprawy')).queryByRole('img', { hidden: true })).not.toBeInTheDocument();
    expect(chip('Moje sprawy')).not.toHaveClass('bg-accent');

    await user.click(chip('Moje sprawy'));
    expect(chip('Moje sprawy')).toHaveAttribute('aria-pressed', 'true');
    expect(chip('Moje sprawy').querySelector('svg')).not.toBeNull();
    expect(new URLSearchParams(router.state.location.search).get('mine')).toBe('1');
    await user.click(chip('Moje sprawy'));
    expect(chip('Moje sprawy')).toHaveAttribute('aria-pressed', 'false');
    expect(router.state.location.search).toBe('');
  });

  it('disable the tabs that cannot hold a pending review while one is on', async () => {
    const { user } = renderApp('/');
    await findPageHeading('Skrzynka');
    await user.click(chip('Po terminie'));
    await waitFor(() => {
      expect(tab(/^W przetwarzaniu/)).toBeDisabled();
    });
    expect(tab(/^Zatwierdzone/)).toBeDisabled();
    expect(tab(/^Odrzucone/)).toBeDisabled();
    expect(tab(/^Wszystkie/)).toBeEnabled();
    expect(tab(/^Do sprawdzenia/)).toBeEnabled();
    expect(tab(/^Z błędem/)).toBeEnabled();
    await user.click(chip('Po terminie'));
    expect(tab(/^Zatwierdzone/)).toBeEnabled();
  });

  it('keep a pending tab, and drop a tab that cannot hold pending reviews', async () => {
    const first = renderApp('/?status=needs_review');
    await findPageHeading('Skrzynka');
    await first.user.click(chip('Moje sprawy'));
    expect(new URLSearchParams(first.router.state.location.search).get('status')).toBe('needs_review');
    first.unmount();

    const second = renderApp('/?status=approved');
    await findPageHeading('Skrzynka');
    await second.user.click(chip('Moje sprawy'));
    expect(new URLSearchParams(second.router.state.location.search).get('status')).toBeNull();
  });
});
