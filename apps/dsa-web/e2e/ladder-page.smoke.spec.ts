/**
 * Smoke test for the limit-up ladder page.
 *
 * Verifies the page header renders, the ladder body (or its empty state) shows
 * up, the terminology panel opens, and the page throws no JS errors. The ladder
 * pool can cold-start slowly, so waits are deliberately generous.
 * Run with: npx playwright test ladder-page.smoke --project=chromium
 */
import { expect, test } from '@playwright/test';

const BASE = process.env.DSA_WEB_URL || 'http://127.0.0.1:8000';

test('ladder page renders the ladder or an explicit empty state', async ({ page }) => {
  test.setTimeout(90000);

  const pageErrors: string[] = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));

  await page.goto(`${BASE}/ladder`, { waitUntil: 'domcontentloaded' });

  // Page title identifies the view.
  await expect(page.getByRole('heading', { name: '连板天梯', level: 1 })).toBeVisible({ timeout: 30000 });

  // Either at least one ladder rung renders, or the friendly empty state does.
  const firstLevel = page.getByTestId('ladder-level').first();
  const emptyState = page.getByTestId('ladder-empty');
  const filterEmpty = page.getByTestId('ladder-filter-empty');
  await expect(firstLevel.or(emptyState).or(filterEmpty).first()).toBeVisible({ timeout: 60000 });

  // The distribution chart is part of the overview and must resolve either way.
  const chart = page.getByTestId('distribution-chart');
  const chartEmpty = page.getByTestId('distribution-empty');
  await expect(chart.or(chartEmpty).first()).toBeVisible({ timeout: 20000 });

  expect(pageErrors).toEqual([]);
});

test('ladder terminology panel explains the jargon', async ({ page }) => {
  test.setTimeout(90000);

  await page.goto(`${BASE}/ladder`, { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { name: '连板天梯', level: 1 })).toBeVisible({ timeout: 30000 });

  await page.getByRole('button', { name: /术语说明/ }).click();

  const guide = page.getByTestId('ladder-guide');
  await expect(guide).toBeVisible({ timeout: 10000 });
  await expect(guide).toContainText('首板');
  await expect(guide).toContainText('晋级率');
  await expect(guide).toContainText('一字板');
});

test('ladder nav entry is present', async ({ page }) => {
  await page.goto(BASE, { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('link', { name: '连板天梯' })).toBeVisible({ timeout: 30000 });
});
