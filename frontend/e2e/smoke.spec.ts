// Smoke test of the foundation: sign in on the mock API, the inbox renders inside the
// shell, and axe finds no WCAG 2.2 A/AA violations in either theme.
import { expect, test } from '@playwright/test';

import { expectNoAxeViolations, mockCounts, openWithTheme, signIn, type Theme } from './helpers';

for (const theme of ['light', 'dark'] satisfies Theme[]) {
  test(`sign in, inbox, no axe violations (${theme})`, async ({ page }) => {
    await openWithTheme(page, '/', theme);

    // Without a session every route leads to the sign-in screen.
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    await expectNoAxeViolations(page, `login (${theme})`);

    await signIn(page);

    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole('navigation', { name: 'Nawigacja główna' })).toBeVisible();
    // The navigation counts come from GraphQL on the mock API.
    await expect(page.getByRole('link', { name: /^Skrzynka \(\d+ do sprawdzenia\)$/ })).toBeVisible();
    await expect(page).toHaveTitle('Skrzynka · Digital Mailroom');
    await expectNoAxeViolations(page, `inbox (${theme})`);
  });
}

test('returns to the requested page after signing in', async ({ page }) => {
  await page.goto('/stats');

  await expect(page).toHaveURL(/\/login\?next=%2Fstats$/);
  await page.getByLabel('E-mail').fill('admin@wektra.example');
  await page.getByLabel('Hasło').fill('demo');
  await page.getByRole('button', { name: 'Zaloguj się' }).click();

  await expect(page.getByRole('heading', { level: 1, name: 'Statystyki' })).toBeVisible();
});

test('live updates: a change on the server reaches the navigation counts without a reload', async ({ page }) => {
  await page.goto('/');
  await signIn(page);
  const { needsReview } = await mockCounts(page);
  await expect(page.getByRole('link', { name: `Skrzynka (${String(needsReview)} do sprawdzenia)` })).toBeVisible();

  // Someone else rejects a document waiting for review (the mock's in-page server).
  await page.evaluate(() => {
    const db = (window as unknown as { __dmMock: { all(): { id: string; status: string; version: number }[]; currentUser(): unknown; reject(user: unknown, id: string, request: object): unknown } }).__dmMock;
    const waiting = db.all().find((document) => document.status === 'NEEDS_REVIEW');
    if (!waiting) throw new Error('no document to reject');
    db.reject(db.currentUser(), waiting.id, { version: waiting.version, reason: 'illegible' });
  });

  await expect(page.getByRole('link', { name: `Skrzynka (${String(needsReview - 1)} do sprawdzenia)` })).toBeVisible();
});
