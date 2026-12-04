import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/** The mock API's demo accounts (src/mocks/fixtures.ts). */
export const ADMIN_EMAIL = 'admin@wektra.example';
export const REVIEWER_EMAIL = 'accounting@wektra.example';
export const MOCK_PASSWORD = 'demo';

export type Theme = 'light' | 'dark';

/**
 * Opens the panel with a theme chosen before the first paint (as a returning user), with
 * reduced motion.
 */
export async function openWithTheme(page: Page, path: string, theme: Theme): Promise<void> {
  // No fade-ins: axe and screenshots see final colours, not a half-transparent overlay.
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.addInitScript((value) => {
    window.localStorage.setItem('dm.theme', value);
  }, theme);
  await page.goto(path);
}

/** Signs in through the form and waits for the inbox. */
export async function signIn(page: Page, email = ADMIN_EMAIL): Promise<void> {
  await expect(page.getByRole('heading', { level: 1, name: 'Zaloguj się' })).toBeVisible();
  await page.getByLabel('E-mail').fill(email);
  await page.getByLabel('Hasło').fill(MOCK_PASSWORD);
  await page.getByRole('button', { name: 'Zaloguj się' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Skrzynka' })).toBeVisible();
}

/** Fails with the list of WCAG 2.2 A/AA violations axe finds on the page. */
export async function expectNoAxeViolations(page: Page, context: string): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  const summary = results.violations.map(
    (violation) => `${violation.id} (${violation.impact ?? 'n/a'}): ${violation.nodes.map((node) => node.target.join(' ')).join(', ')}`,
  );
  expect(summary, `axe violations on ${context}`).toEqual([]);
}

/**
 * Fails when the page scrolls sideways (wider than the window): content must wrap or
 * scroll inside its own strip at every width, 375 px included.
 */
export async function expectNoSideScroll(page: Page, context: string): Promise<void> {
  const sizes = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
    wide: [...document.querySelectorAll<HTMLElement>('body *')]
      .filter((element) => element.getBoundingClientRect().right > window.innerWidth + 1)
      .slice(0, 5)
      .map((element) => `${element.tagName}.${(element.getAttribute('class') ?? '').slice(0, 60)}`),
  }));
  expect(sizes.scrollWidth, `${context} scrolls sideways (${sizes.wide.join(', ')})`).toBeLessThanOrEqual(sizes.innerWidth);
}

/**
 * How many documents the mock in the page holds, all and waiting for review: tests derive
 * their expected counts from the fixtures instead of repeating numbers.
 */
export async function mockCounts(page: Page): Promise<{ total: number; needsReview: number }> {
  return page.evaluate(() => {
    const db = (window as unknown as { __dmMock: { all(): { status: string }[] } }).__dmMock;
    const all = db.all();
    return { total: all.length, needsReview: all.filter((document) => document.status === 'NEEDS_REVIEW').length };
  });
}
