// The review assignment on the document page (one-click "assign to me", the admin's
// editor, release, Escape), its own counter (contract D3: an assignment never disturbs
// corrections in the form), the gate on decisions while another reviewer holds the review
// (D4, including the 403 a stale page meets), and the journal's wording.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, findToast, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

const RULE_FAILED_PDF = '0b8c4aff-1755-571b-afbf-a413d22621a7';

function record(id: string) {
  const found = mockDb.find(id);
  if (!found) throw new Error(`no fixture ${id}`);
  return found;
}

const region = () => screen.getByRole('region', { name: 'Przypisanie sprawy' });
const decisionButtons = () => {
  const bar = screen.queryByRole('region', { name: 'Decyzja' });
  return bar ? within(bar).getAllByRole('button').map((button) => button.textContent) : [];
};

let wideLayout: { mockRestore: () => void } | undefined;
function useWideLayout(): void {
  wideLayout = vi.spyOn(window, 'matchMedia').mockImplementation(
    (query: string) =>
      ({
        matches: query.includes('min-width'),
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(() => false),
      }) as unknown as MediaQueryList,
  );
}
afterEach(() => {
  wideLayout?.mockRestore();
  wideLayout = undefined;
});

/** The request bodies the panel sends to `POST /api/documents/{id}/<action>`. */
function captureBodies(action: string): unknown[] {
  const bodies: unknown[] = [];
  const listener = ({ request }: { request: Request }) => {
    if (new RegExp(`/api/documents/[^/]+/${action}$`).test(request.url)) {
      void request.clone().json().then((body: unknown) => bodies.push(body));
    }
  };
  server.events.on('request:start', listener);
  onTestFinished(() => {
    server.events.removeListener('request:start', listener);
  });
  return bodies;
}

describe('review assignment: reviewer', () => {
  it('takes an unassigned review in one click, with the assignment version, then releases it', async () => {
    const bodies = captureBodies('assignment');
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    expect(within(region()).getByText('Brak')).toBeInTheDocument();
    // No select with a single option: one click does it.
    expect(within(region()).queryByRole('combobox')).not.toBeInTheDocument();

    await user.click(within(region()).getByRole('button', { name: 'Przypisz do mnie' }));
    expect(await findToast('Sprawa jest przypisana do Ciebie')).toBeInTheDocument();
    expect(await within(region()).findByText('Anna Nowak (Ty)')).toBeInTheDocument();
    expect(bodies[0]).toEqual({ assigneeId: ACCOUNTING_REVIEWER.id, dueOn: null, assignmentVersion: 1 });
    expect(record(RULE_FAILED_PDF)).toMatchObject({ version: 5, assignmentVersion: 2 });
    // Their own review: change the date or let it go.
    expect(within(region()).getByRole('button', { name: 'Ustaw termin' })).toBeInTheDocument();

    await user.click(within(region()).getByRole('button', { name: 'Zwolnij sprawę' }));
    expect(await findToast('Zwolniono sprawę')).toBeInTheDocument();
    expect(await within(region()).findByText('Brak')).toBeInTheDocument();
    expect(record(RULE_FAILED_PDF).reviewAssignment?.assignee).toBeNull();
  });

  it('closes the editor with Escape and gives the focus back to the button that opened it', async () => {
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(within(region()).getByRole('button', { name: 'Przypisz z terminem' }));
    const date = within(region()).getByLabelText('Termin weryfikacji (opcjonalny)');
    await waitFor(() => {
      expect(date).toHaveFocus();
    });
    await user.keyboard('{Escape}');
    expect(within(region()).queryByLabelText('Termin weryfikacji (opcjonalny)')).not.toBeInTheDocument();
    await waitFor(() => {
      expect(within(region()).getByRole('button', { name: 'Przypisz z terminem' })).toHaveFocus();
    });
    expect(record(RULE_FAILED_PDF).assignmentVersion).toBe(1);
  });

  it('shows an overdue review as a badge next to its date', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ACCOUNTING_REVIEWER.id, dueOn: '2020-01-02' });
    renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    const due = within(region()).getByText('Termin weryfikacji').closest('div') as HTMLElement;
    expect(due).toHaveTextContent(/2 sty 2020\s*Po terminie/);
  });
});

describe('review assignment: admin', () => {
  it('assigns with a select and a date, and the journal says what changed in words', async () => {
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(within(region()).getByRole('button', { name: 'Przypisz sprawę' }));
    const select = within(region()).getByRole('combobox', { name: 'Osoba prowadząca' });
    await waitFor(() => {
      expect(select).toHaveFocus();
    });
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual(['Bez osoby prowadzącej', 'Anna Nowak', 'Tomasz Lewandowski']);
    // Nothing changed yet: nothing to save.
    expect(within(region()).getByRole('button', { name: 'Zapisz' })).toBeDisabled();
    await user.selectOptions(select, ACCOUNTING_REVIEWER.id);
    fireEvent.change(within(region()).getByLabelText('Termin weryfikacji'), { target: { value: '2026-12-31' } });
    await user.click(within(region()).getByRole('button', { name: 'Zapisz' }));
    expect(await findToast('Zapisano przypisanie')).toBeInTheDocument();
    expect(await within(region()).findByText('Anna Nowak')).toBeInTheDocument();
    expect(within(region()).getByText('31 gru 2026')).toBeInTheDocument();

    // The journal says what changed, before and after, in words.
    const journal = screen.getByRole('region', { name: 'Dziennik zmian' });
    expect(await within(journal).findByText('Zmieniono przypisanie')).toBeInTheDocument();
    const rows = within(journal).getAllByRole('definition').map((cell) => cell.textContent);
    expect(rows).toContain('brakzmieniono naAnna Nowak');
    expect(rows).toContain('brak terminuzmieniono na31 gru 2026');
  });

  it('keeps corrections typed in the form when someone else changes only the assignment (D3)', async () => {
    useWideLayout();
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221.25');

    // Another admin sets a due date: the event carries the same version, a newer assignment.
    act(() => {
      mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: null, dueOn: '2026-12-31' });
    });
    expect(await within(region()).findByText('31 gru 2026')).toBeInTheDocument();
    expect(gross).toHaveValue('3221.25');
    expect(screen.queryByText('Dokument zmienił się w trakcie poprawiania')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Popraw i zatwierdź' })).toBeEnabled();
  });

  it('says when the assignment changed under an open editor (409 assignment_version_conflict)', async () => {
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(within(region()).getByRole('button', { name: 'Przypisz sprawę' }));
    await user.selectOptions(within(region()).getByRole('combobox'), ADMIN.id);
    // Someone else saved first; this tab has not heard of it yet.
    record(RULE_FAILED_PDF).assignmentVersion += 1;
    await user.click(within(region()).getByRole('button', { name: 'Zapisz' }));
    expect(await findToast('Dokument zmienił się w międzyczasie')).toBeInTheDocument();
    // (Radix repeats a notification in its own announcer, hence "all".)
    expect(screen.getAllByText(/Przypisanie zmieniło się w międzyczasie/)[0]).toBeInTheDocument();
    expect(within(region()).queryByRole('combobox')).not.toBeInTheDocument();
  });
});

describe('review assignment: another reviewer holds the review (D4)', () => {
  it('shows who holds it and offers no decision', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ADMIN.id, dueOn: null });
    renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    expect(within(region()).getByText(/Sprawę prowadzi Tomasz Lewandowski\. Decyzję może podjąć ta osoba albo administrator\./)).toBeInTheDocument();
    expect(within(region()).queryByRole('button')).not.toBeInTheDocument();
    expect(decisionButtons()).toEqual([]);
  });

  it('the admin and the assignee keep their decisions', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ACCOUNTING_REVIEWER.id, dueOn: null });
    renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    expect(decisionButtons()).toContain('Odrzuć');
    expect(screen.queryByText(/Sprawę prowadzi/)).not.toBeInTheDocument();
  });

  it('a page that missed the takeover meets 403 review_assigned_elsewhere: it says so and shows the current state', async () => {
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('button', { name: 'Odrzuć' }));
    const dialog = await screen.findByRole('dialog', { name: 'Odrzucić dokument?' });
    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'illegible');
    // The admin takes the review while the dialog is open.
    act(() => {
      mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ADMIN.id, dueOn: null });
    });
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));

    expect(await screen.findByText(/Tę sprawę prowadzi teraz inna osoba/)).toBeInTheDocument();
    await waitFor(() => {
      expect(decisionButtons()).toEqual([]);
    });
    expect(screen.getByText(/Sprawę prowadzi Tomasz Lewandowski/)).toBeInTheDocument();
    expect(record(RULE_FAILED_PDF).status).toBe('NEEDS_REVIEW');
  });

  it('corrections in progress are not saved when the review is taken over, and the page says why', async () => {
    useWideLayout();
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221.25');
    act(() => {
      mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ADMIN.id, dueOn: null });
    });
    expect(await screen.findByText('Sprawę prowadzi teraz ktoś inny')).toBeInTheDocument();
    expect(screen.queryByText('Dokumentu nie można już poprawiać')).not.toBeInTheDocument();
  });
});

describe('review assignment: focus and notices', () => {
  it('Cancel gives the focus back to the button that opened the editor', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ACCOUNTING_REVIEWER.id, dueOn: null });
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    // Their own review: "set a due date" is the first button, "release" the second.
    await user.click(within(region()).getByRole('button', { name: 'Ustaw termin' }));
    await user.click(within(region()).getByRole('button', { name: 'Anuluj' }));
    await waitFor(() => {
      expect(within(region()).getByRole('button', { name: 'Ustaw termin' })).toHaveFocus();
    });
  });

  it('says the assignment changed under the editor until the next change, and can be dismissed', async () => {
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(within(region()).getByRole('button', { name: 'Przypisz z terminem' }));
    // The admin takes the review: this reviewer can no longer edit it.
    act(() => {
      mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ADMIN.id, dueOn: null });
    });
    const notice = await within(region()).findByText('Przypisanie zmieniło się w trakcie edycji.');
    expect(notice).toBeInTheDocument();
    // The admin releases it again: a newer assignment, the old notice is gone.
    act(() => {
      mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 2, assigneeId: null, dueOn: null });
    });
    await waitFor(() => {
      expect(within(region()).queryByText('Przypisanie zmieniło się w trakcie edycji.')).not.toBeInTheDocument();
    });

    // Dismissed by hand.
    await user.click(within(region()).getByRole('button', { name: 'Przypisz z terminem' }));
    act(() => {
      mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 3, assigneeId: ADMIN.id, dueOn: null });
    });
    await within(region()).findByText('Przypisanie zmieniło się w trakcie edycji.');
    await user.click(within(region()).getByRole('button', { name: 'Ukryj' }));
    expect(within(region()).queryByText('Przypisanie zmieniło się w trakcie edycji.')).not.toBeInTheDocument();
  });
});

describe('review assignment: a decided review (M1)', () => {
  it('another reviewer sees no "held by" and no assignment section once it is approved', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ADMIN.id, dueOn: '2020-01-02' });
    mockDb.approve(ADMIN, RULE_FAILED_PDF, { version: 5 });
    renderApp(`/documents/${RULE_FAILED_PDF}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    await screen.findByText('Zatwierdzony', { selector: 'p' });
    expect(screen.queryByRole('region', { name: 'Przypisanie sprawy' })).not.toBeInTheDocument();
    expect(screen.queryByText(/Sprawę prowadzi/)).not.toBeInTheDocument();
    expect(screen.queryByText('Po terminie')).not.toBeInTheDocument();
    expect(screen.queryByText('Sprawę prowadzi teraz ktoś inny')).not.toBeInTheDocument();
  });

  it('a failed document that is not a pending review shows no assignment line in the inbox', async () => {
    const failed = record('7b929e10-06ee-5210-a735-6bea687998e3'); // 09, failed at extraction
    failed.reviewAssignment = { pending: false, assignee: { id: ADMIN.id, displayName: ADMIN.displayName }, dueOn: '2020-01-02', overdue: false };
    renderApp('/');
    const link = await screen.findByRole('link', { name: 'invoice-image-0002-scan.jpg' });
    const card = link.closest('li') as HTMLElement;
    expect(card).not.toHaveTextContent('Prowadzi');
    expect(card).not.toHaveTextContent('Termin');
  });
});
