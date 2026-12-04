// QA of every main view in a real browser on the mock API: axe on inbox, document details,
// errors, statistics, login and the not-found page, each with its empty and error states,
// in both themes at 375 and 1280 px; a keyboard-only flow from login to an approved
// document; live announcements; and, in English, a scan for Polish diacritics in the
// interface text.
import { expect, test, type Locator, type Page } from '@playwright/test';

import { expectNoAxeViolations, expectNoSideScroll, MOCK_PASSWORD, openWithTheme, signIn, ADMIN_EMAIL, type Theme } from './helpers';

const DOC_NEEDS_REVIEW = { id: '90f3bbaf-7dc6-5bd7-a45e-56d29ef32cb7', name: 'invoice-pdf-0000.pdf' };
const DOC_RULE_FAILED = { id: '0b8c4aff-1755-571b-afbf-a413d22621a7', name: 'invoice-pdf-0002.pdf' };
const SCAN_ID = '7b929e10-06ee-5210-a735-6bea687998e3';
const DOC_TRAINEE = { id: '9f5bd7c8-b157-598e-9878-1903948df7c0', name: 'trainee_request-pdf-0002.pdf' };
const DOC_EMAIL = { id: '64676837-4fd5-53d5-be9b-029f43e1ef7c', name: 'customer_email-eml-0002.eml' };

interface MockDbHandle {
  all(): { id: string; status: string; version: number; file: { filename: string } }[];
  currentUser(): unknown;
  upload(user: unknown, file: { name: string; type: string; size: number; sha256: string }): { id: string };
  retry(user: unknown, id: string, request: { version: number }): unknown;
}

type Fake = { match: string; kind: 'error' } | { match: string; kind: 'json'; body: unknown };

const EMPTY_PAGE = { nodes: [], pageInfo: { hasNextPage: false, endCursor: null }, totalCount: 0 };
const EMPTY_INBOX: Fake = {
  match: 'query InboxDocuments',
  kind: 'json',
  body: { data: { documents: { ...EMPTY_PAGE, statusCounts: [] } } },
};
const EMPTY_FAILED: Fake = { match: 'query FailedDocuments', kind: 'json', body: { data: { failedDocuments: EMPTY_PAGE } } };
const error = (match: string): Fake => ({ match, kind: 'error' });

/**
 * Makes GraphQL queries containing `match` answer with a fixed response (an empty list, or
 * a 500), by wrapping `fetch` in the page: the mock API lives in a service worker, where
 * Playwright's `page.route` cannot reach. The fakes live in sessionStorage so they survive
 * a navigation; `setFakes(page, [])` clears them.
 */
async function installFakes(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      const read = (): Fake[] => {
        try {
          return JSON.parse(window.sessionStorage.getItem('dm.qa.fakes') ?? '[]') as Fake[];
        } catch {
          return [];
        }
      };
      const fakes = read();
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      const body = typeof init?.body === 'string' ? init.body : '';
      if (url.includes('/graphql')) {
        const fake = fakes.find((candidate) => body.includes(candidate.match));
        if (fake) {
          const headers = { 'Content-Type': 'application/json' };
          return Promise.resolve(
            fake.kind === 'error'
              ? new Response(JSON.stringify({ code: 'internal_error' }), { status: 500, headers })
              : new Response(JSON.stringify(fake.body), { status: 200, headers }),
          );
        }
      }
      return realFetch(input, init);
    };
  });
}

async function setFakes(page: Page, fakes: Fake[]): Promise<void> {
  await page.evaluate((value) => {
    window.sessionStorage.setItem('dm.qa.fakes', JSON.stringify(value));
  }, fakes);
}

async function viewport(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: width < 800 ? 812 : 900 });
}

/** Opens a path with the fakes set before the page loads. */
async function visit(page: Page, path: string, fakes: Fake[] = []): Promise<void> {
  await setFakes(page, fakes);
  await page.goto(path);
}

async function tabTo(page: Page, target: Locator, max = 120): Promise<void> {
  for (let step = 0; step < max; step++) {
    const focused = await target.evaluate((element) => element === document.activeElement).catch(() => false);
    if (focused) return;
    await page.keyboard.press('Tab');
  }
  throw new Error(`Could not reach ${target.toString()} with Tab in ${String(max)} steps`);
}

test.setTimeout(240_000);

for (const theme of ['light', 'dark'] satisfies Theme[]) {
  for (const width of [375, 1280]) {
    test(`axe: every view and its empty and error states (${theme}, ${String(width)} px)`, async ({ page }) => {
      const where = (name: string) => `${name} (${theme}, ${String(width)} px)`;
      await installFakes(page);
      await viewport(page, width);

      // Login: plain, and after a refused password (the error is announced and described).
      await openWithTheme(page, '/login', theme);
      await expect(page.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeVisible({ timeout: 90_000 });
      await expectNoAxeViolations(page, where('login'));
      await page.getByLabel('E-mail').fill(ADMIN_EMAIL);
      await page.getByLabel('Hasło').fill('zle-haslo');
      await page.getByRole('button', { name: 'Zaloguj się' }).click();
      await expect(page.getByRole('alert').or(page.locator('[aria-invalid="true"]')).first()).toBeVisible();
      await expectNoAxeViolations(page, where('login, refused'));
      await page.getByLabel('Hasło').fill(MOCK_PASSWORD);
      await page.getByRole('button', { name: 'Zaloguj się' }).click();
      await expect(page.getByRole('heading', { level: 1, name: 'Skrzynka' })).toBeVisible();

      // Inbox: list, filtered empty, truly empty, load failure.
      await expect(page.getByRole('link', { name: DOC_RULE_FAILED.name })).toBeVisible();
      await expectNoAxeViolations(page, where('inbox'));
      await expectNoSideScroll(page, where('inbox'));
      await visit(page, '/?q=nie-ma-takiego-dokumentu');
      await expect(page.getByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeVisible();
      await expectNoAxeViolations(page, where('inbox, no results'));
      await visit(page, '/', [EMPTY_INBOX]);
      await expect(page.getByRole('heading', { level: 2, name: 'Skrzynka jest pusta' })).toBeVisible();
      await expectNoAxeViolations(page, where('inbox, empty'));
      await visit(page, '/', [error('query InboxDocuments')]);
      await expect(page.getByRole('heading', { level: 2, name: 'Nie udało się wczytać dokumentów' })).toBeVisible();
      await expectNoAxeViolations(page, where('inbox, load failure'));

      // Document details: a normal document, an unknown id, a failed load.
      await visit(page, `/documents/${DOC_NEEDS_REVIEW.id}`);
      await expect(page.getByRole('heading', { level: 1, name: DOC_NEEDS_REVIEW.name })).toBeVisible();
      await expect(page.getByRole('heading', { level: 2, name: 'Historia przetwarzania' })).toBeVisible();
      await page.waitForFunction(() =>
        [...document.querySelectorAll<HTMLImageElement>('main img')].every((image) => image.complete && image.naturalWidth > 0),
      );
      await expectNoAxeViolations(page, where('document'));
      await expectNoSideScroll(page, where('document'));
      // A trainee request and a customer e-mail: their own fields, states and findings.
      for (const record of [DOC_TRAINEE, DOC_EMAIL]) {
        await visit(page, `/documents/${record.id}`);
        await expect(page.getByRole('heading', { level: 1, name: record.name })).toBeVisible();
        await expect(page.getByRole('heading', { level: 2, name: 'Historia przetwarzania' })).toBeVisible();
        if (width < 1024) await page.getByRole('tab', { name: /Dane/ }).click();
        await expect(page.getByText('Niezgodne z regułą').first()).toBeVisible();
        await expectNoAxeViolations(page, where(record.name));
        await expectNoSideScroll(page, where(record.name));
      }
      await visit(page, '/documents/00000000-0000-4000-8000-000000000000');
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      await expectNoAxeViolations(page, where('document, not found'));
      await visit(page, `/documents/${DOC_NEEDS_REVIEW.id}`, [error('query DocumentDetail')]);
      await expect(page.getByRole('button', { name: 'Spróbuj ponownie' })).toBeVisible();
      await expectNoAxeViolations(page, where('document, load failure'));

      // Errors view: list, empty, load failure.
      await visit(page, '/failed');
      await expect(page.getByRole('heading', { level: 2, name: '2 dokumenty z błędem' })).toBeVisible();
      await expectNoAxeViolations(page, where('errors'));
      await expectNoSideScroll(page, where('errors'));
      await visit(page, '/failed', [EMPTY_FAILED]);
      await expect(page.getByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeVisible();
      await expectNoAxeViolations(page, where('errors, empty'));
      await visit(page, '/failed', [error('query FailedDocuments')]);
      await expect(page.getByRole('heading', { level: 2, name: 'Nie udało się wczytać danych' })).toBeVisible();
      await expectNoAxeViolations(page, where('errors, load failure'));

      // Statistics: default, with the table open, empty period, load failure.
      await visit(page, '/stats');
      await expect(page.getByText('Przyjęte dokumenty', { exact: true })).toBeVisible();
      await expectNoAxeViolations(page, where('statistics'));
      await expectNoSideScroll(page, where('statistics'));
      // The export menu open: the rest of the page stays reachable and visible to assistive technology.
      await page.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' }).click();
      await expect(page.getByRole('menu')).toBeVisible();
      await expectNoAxeViolations(page, where('statistics, export menu open'));
      await page.keyboard.press('Escape');
      await expect(page.getByRole('menu')).toHaveCount(0);
      await page.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' }).click();
      await expect(page.getByRole('table', { name: /Przepustowość dzienna/ })).toBeVisible();
      await expectNoAxeViolations(page, where('statistics, table open'));
      await visit(page, '/stats?from=2025-01-01&to=2025-01-31');
      await expect(page.getByRole('heading', { level: 2, name: 'W tym okresie nie przyjęto dokumentów' })).toBeVisible();
      await expectNoAxeViolations(page, where('statistics, empty period'));
      await visit(page, '/stats', [error('query Stats')]);
      await expect(page.getByRole('heading', { level: 2, name: 'Nie udało się wczytać danych' })).toBeVisible();
      await expectNoAxeViolations(page, where('statistics, load failure'));

      // Not found.
      await visit(page, '/nie-ma-takiej-strony');
      await expect(page.getByText('404')).toBeVisible();
      await expectNoAxeViolations(page, where('not found'));
      await setFakes(page, []);
    });
  }
}

test('keyboard only: login, inbox, a document, approve', async ({ page }) => {
  await installFakes(page);
  await viewport(page, 1280);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/');
  await expect(page.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeVisible({ timeout: 90_000 });

  // Login with Tab, typing and Enter only.
  await tabTo(page, page.getByLabel('E-mail'));
  await page.keyboard.type(ADMIN_EMAIL);
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Hasło')).toBeFocused();
  await page.keyboard.type(MOCK_PASSWORD);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { level: 1, name: 'Skrzynka' })).toBeVisible();

  // The first Tab stop of a page is the skip link (the session survives a reload).
  await page.goto('/');
  await expect(page.getByRole('heading', { level: 1, name: 'Skrzynka' })).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Przejdź do treści' })).toBeFocused();

  // Status tab with the keyboard: the filter lands in the URL.
  const needsReview = page.getByRole('group', { name: 'Status dokumentów' }).getByRole('button', { name: /^Do sprawdzenia/ });
  await tabTo(page, needsReview);
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/status=needs_review/);

  // Open the document from the list.
  const link = page.getByRole('link', { name: DOC_NEEDS_REVIEW.name });
  await tabTo(page, link);
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/documents/${DOC_NEEDS_REVIEW.id}$`));
  await expect(page.getByRole('heading', { level: 1, name: DOC_NEEDS_REVIEW.name })).toBeVisible();

  // Approve.
  const approve = page.getByRole('button', { name: 'Zatwierdź', exact: true });
  await expect(approve).toBeVisible();
  await tabTo(page, approve);
  await page.keyboard.press('Enter');
  // A failed rule or unconfirmed fields always ask first: the dialog holds focus and Enter
  // on its button confirms.
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator(':focus')).toHaveCount(1);
  await tabTo(page, dialog.getByRole('button', { name: /Zatwierdź/ }).last());
  // The success is in a live region, so a screen reader hears it.
  // Radix speaks through a separate, short-lived status region.
  const announcement = page.locator('[role="status"], [role="alert"]', { hasText: 'Zatwierdzono dokument' }).first();
  await Promise.all([expect(announcement).toBeAttached(), page.keyboard.press('Enter')]);
  await expect(page.getByText('Zatwierdzono dokument').first()).toBeVisible();
  await expect(page.getByRole('region', { name: 'Decyzja' })).toHaveCount(0);
  // Focus is somewhere usable, not lost on the body.
  await expect(page.getByRole('heading', { level: 1 })).toBeFocused();
});

test('Escape closes the upload dialog and gives focus back, and the dialog traps Tab', async ({ page }) => {
  await installFakes(page);
  await viewport(page, 1280);
  await openWithTheme(page, '/', 'light');
  await signIn(page);
  const opener = page.getByRole('button', { name: 'Prześlij dokumenty' });
  await opener.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
  await expect(dialog).toBeVisible();
  for (let step = 0; step < 8; step++) {
    await page.keyboard.press('Tab');
    expect(await dialog.evaluate((element) => element.contains(document.activeElement))).toBe(true);
  }
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();
});

test('live announcements: inbox rows, the Errors list and an upload are spoken through polite regions', async ({ page }) => {
  await installFakes(page);
  await viewport(page, 1280);
  await openWithTheme(page, '/', 'light');
  await signIn(page);
  await expect(page.getByRole('link', { name: DOC_RULE_FAILED.name })).toBeVisible();
  await page.mouse.move(0, 0);

  const live = page.getByTestId('inbox-live');
  await expect(live).toHaveAttribute('role', 'status');
  await page.evaluate(() => {
    const db = (window as unknown as { __dmMock: MockDbHandle }).__dmMock;
    db.upload(db.currentUser(), { name: 'ogloszenie.pdf', type: 'application/pdf', size: 1000, sha256: 'f'.repeat(64) });
  });
  await expect(live).toHaveText(/1 nowy dokument/);

  // An upload in the dialog: the dialog's own status region says it is done.
  await page.getByRole('button', { name: 'Prześlij dokumenty' }).click();
  const dialog = page.getByRole('dialog', { name: 'Prześlij dokumenty' });
  await dialog.getByTestId('upload-input').setInputFiles({
    name: 'skan-do-ogloszenia.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n% unique content for the announcement test\n%%EOF\n'),
  });
  await expect(dialog.getByRole('status')).toHaveText('skan-do-ogloszenia.pdf: przesłano.');
  await page.keyboard.press('Escape');

  // The Errors list changed by someone else: announced, not only redrawn.
  await page.getByRole('link', { name: /^Błędy/ }).click();
  await expect(page.getByRole('heading', { level: 2, name: '2 dokumenty z błędem' })).toBeVisible();
  await page.evaluate((id) => {
    const db = (window as unknown as { __dmMock: MockDbHandle }).__dmMock;
    const document = db.all().find((candidate) => candidate.id === id);
    if (!document) throw new Error('no failed scan');
    db.retry(db.currentUser(), id, { version: document.version });
  }, SCAN_ID);
  await expect(page.getByText('Lista się zmieniła: 1 dokument z błędem.')).toBeAttached();
  await expect(page.locator('p[role="status"][aria-live="polite"]', { hasText: 'Lista się zmieniła' })).toHaveCount(1);
});

// ------------------------------------------------------------------ English: no Polish

/** Letters that exist in Polish and not in English. */
const POLISH = /[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]/;

/** The interface text of the page: labels, headings, buttons, status text, and the text attributes. */
async function interfaceText(page: Page): Promise<{ where: string; text: string }[]> {
  return page.evaluate(() => {
    const found: { where: string; text: string }[] = [];
    const add = (where: string, text: string | null | undefined) => {
      const value = (text ?? '').trim();
      if (value) found.push({ where, text: value });
    };
    add('title', document.title);
    // Text of the interface: not table cells and links in lists, which carry the documents' own data.
    const selector =
      'h1,h2,h3,h4,button,label,legend,th,caption,dt,summary,option,[role="status"],[role="alert"],[role="radio"],nav a,h1 ~ p,legend ~ p';
    for (const element of document.querySelectorAll(selector)) {
      if (element.closest('[lang="pl"]')) continue;
      // The organisation's own name is a proper noun, not interface text.
      add(element.tagName.toLowerCase(), element.textContent.replaceAll('Centrum Szkoleń Zawodowych Wektra', ''));
    }
    for (const element of document.querySelectorAll('[aria-label],[placeholder],[title],[alt]')) {
      for (const name of ['aria-label', 'placeholder', 'title', 'alt']) add(`@${name}`, element.getAttribute(name));
    }
    for (const element of document.querySelectorAll('[aria-valuetext],[aria-description]')) {
      add('@aria-valuetext', element.getAttribute('aria-valuetext'));
    }
    return found;
  });
}

async function expectEnglish(page: Page, name: string): Promise<void> {
  const leaks = (await interfaceText(page)).filter((entry) => POLISH.test(entry.text));
  expect(
    leaks.map((entry) => `${entry.where}: ${entry.text.slice(0, 120)}`),
    `Polish letters in the English interface: ${name}`,
  ).toEqual([]);
}

test('in English no Polish diacritics leak into the interface text of any view or state', async ({ page }) => {
  await installFakes(page);
  await viewport(page, 1280);
  await page.addInitScript(() => {
    window.localStorage.setItem('dm.language', 'en');
  });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/login');
  await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible({ timeout: 90_000 });
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  await expectEnglish(page, 'login');
  await page.getByLabel('E-mail').fill(ADMIN_EMAIL);
  await page.getByLabel('Password').fill('wrong');
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('alert').or(page.locator('[aria-invalid="true"]')).first()).toBeVisible();
  await expectEnglish(page, 'login, refused');
  await page.getByLabel('Password').fill(MOCK_PASSWORD);
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Inbox' })).toBeVisible();

  await expect(page.getByRole('link', { name: DOC_RULE_FAILED.name })).toBeVisible();
  await expectEnglish(page, 'inbox');
  await page.getByRole('button', { name: 'Upload documents' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByTestId('upload-input').setInputFiles([
    { name: 'a.txt', mimeType: 'text/plain', buffer: Buffer.from('x') },
    { name: 'empty.pdf', mimeType: 'application/pdf', buffer: Buffer.alloc(0) },
    { name: 'ok.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4 english') },
    { name: 'ok-again.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4 english') },
  ]);
  await expect(dialog.getByRole('listitem')).toHaveCount(4);
  await expect(dialog.getByRole('listitem').nth(3)).toContainText(/already/i);
  await expectEnglish(page, 'upload dialog');
  await page.keyboard.press('Escape');

  await visit(page, '/?q=nothing-like-this');
  await expect(page.getByRole('heading', { level: 2 }).first()).toBeVisible();
  await expectEnglish(page, 'inbox, no results');
  await visit(page, '/', [EMPTY_INBOX]);
  await expect(page.getByRole('heading', { level: 2, name: 'The inbox is empty' })).toBeVisible();
  await expectEnglish(page, 'inbox, empty');
  await visit(page, '/', [error('query InboxDocuments')]);
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expectEnglish(page, 'inbox, load failure');

  await visit(page, `/documents/${DOC_NEEDS_REVIEW.id}`);
  await expect(page.getByRole('heading', { level: 1, name: DOC_NEEDS_REVIEW.name })).toBeVisible();
  await expect(page.getByRole('heading', { level: 2, name: 'Processing history' })).toBeVisible();
  await expectEnglish(page, 'document');
  await visit(page, `/documents/${DOC_RULE_FAILED.id}`);
  await expect(page.getByRole('heading', { level: 2, name: 'Processing history' })).toBeVisible();
  await expectEnglish(page, 'document with rule findings');
  await page.getByRole('button', { name: 'Reject' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expectEnglish(page, 'reject dialog');
  await page.keyboard.press('Escape');
  await visit(page, '/documents/00000000-0000-4000-8000-000000000000');
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  await expectEnglish(page, 'document, not found');

  await visit(page, '/failed');
  await expect(page.getByRole('heading', { level: 1, name: 'Errors' })).toBeVisible();
  await expect(page.getByRole('heading', { level: 2 }).first()).toBeVisible();
  await expectEnglish(page, 'errors');
  await visit(page, '/failed', [EMPTY_FAILED]);
  await expect(page.getByRole('heading', { level: 2 }).first()).toBeVisible();
  await expectEnglish(page, 'errors, empty');
  await visit(page, '/failed', [error('query FailedDocuments')]);
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expectEnglish(page, 'errors, load failure');

  await visit(page, '/stats');
  await expect(page.getByRole('heading', { level: 1, name: 'Statistics' })).toBeVisible();
  await expect(page.getByText('Documents received', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Show the daily data as a table' }).click();
  await expectEnglish(page, 'statistics');
  await visit(page, '/stats?from=2025-01-01&to=2025-01-31');
  await expect(page.getByRole('heading', { level: 2 }).first()).toBeVisible();
  await expectEnglish(page, 'statistics, empty period');
  await visit(page, '/stats', [error('query Stats')]);
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expectEnglish(page, 'statistics, load failure');

  await visit(page, '/nothing-here');
  await expect(page.getByText('404')).toBeVisible();
  await expectEnglish(page, 'not found');
  await setFakes(page, []);
});
