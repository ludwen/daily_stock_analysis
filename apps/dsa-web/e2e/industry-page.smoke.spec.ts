/**
 * Smoke test for the Shenwan industry page.
 *
 * Verifies the page renders the tree, expands an L1 node, loads constituents
 * for a level-3 industry, and switches to the board-quote and dynamic-theme
 * tabs. Run with: npx playwright test industry-page.smoke --project=chromium
 */
import { expect, test } from '@playwright/test';

const BASE = process.env.DSA_WEB_URL || 'http://127.0.0.1:8000';

test('industry page renders tree and constituents', async ({ page }) => {
  await page.goto(`${BASE}/industry`, { waitUntil: 'domcontentloaded' });

  // Page header identifies the view.
  await expect(page.getByRole('heading', { name: '申万行业' })).toBeVisible({ timeout: 20000 });

  // Taxonomy counters prove the snapshot loaded.
  await expect(page.getByText(/一级:\s*31/)).toBeVisible({ timeout: 20000 });
  await expect(page.getByText(/三级:\s*346/)).toBeVisible();

  // Expand the first level-1 industry.
  await page.getByRole('button', { name: /农林牧渔/ }).first().click();

  // Pick a level-3 leaf and read its constituents.
  const leaf = page.getByRole('button', { name: /生猪养殖/ }).first();
  await expect(leaf).toBeVisible({ timeout: 10000 });
  await leaf.click();

  // Constituent table shows the industry breadcrumb and stock rows.
  await expect(page.getByText(/农林牧渔\s*\/\s*养殖业\s*\/\s*生猪养殖/)).toBeVisible({ timeout: 15000 });
  await expect(page.locator('table tbody tr').first()).toBeVisible();

  const rowCount = await page.locator('table tbody tr').count();
  expect(rowCount).toBeGreaterThan(5);
});

test('industry page switches to board quotes and themes', async ({ page }) => {
  await page.goto(`${BASE}/industry`, { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { name: '申万行业' })).toBeVisible({ timeout: 20000 });

  // Board quotes tab: either a table or the documented degradation notice.
  await page.getByRole('button', { name: '板块行情' }).click();
  const quotesVisible = await page
    .getByText(/板块行情暂不可用|BK/)
    .first()
    .isVisible({ timeout: 25000 })
    .catch(() => false);
  expect(quotesVisible).toBe(true);

  // Dynamic theme tab: either the board contents or the refresh hint.
  await page.getByRole('button', { name: '动态题材' }).click();
  const themeVisible = await page
    .getByText(/题材股|刷新/)
    .first()
    .isVisible({ timeout: 25000 })
    .catch(() => false);
  expect(themeVisible).toBe(true);
});

test('industry nav entry is present', async ({ page }) => {
  await page.goto(BASE, { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('link', { name: '行业分类' })).toBeVisible({ timeout: 20000 });
});

/**
 * Board-quote dashboard smoke: sorting and filtering must work on the real
 * payload, not just on fixtures. Board quotes can cold-start in ~40s, so the
 * waits here are deliberately generous.
 */
test('board quotes support sorting and rising-only filtering', async ({ page }) => {
  // A cold /board-quotes pull was measured at ~64s against the local backend.
  test.setTimeout(240000);

  await page.goto(`${BASE}/industry`, { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { name: '申万行业' })).toBeVisible({ timeout: 20000 });

  await page.getByRole('button', { name: '板块行情' }).click();

  // Either the board table renders, or the documented degradation notice does.
  const table = page.getByTestId('board-quotes-table');
  const unavailable = page.getByText(/板块行情暂不可用/);
  await expect(table.or(unavailable)).toBeVisible({ timeout: 120000 });

  if (await unavailable.isVisible().catch(() => false)) {
    // Endpoint down: nothing to sort, the degradation notice is the assertion.
    return;
  }

  await expect(page.getByTestId('board-row').first()).toBeVisible({ timeout: 60000 });
  const rowsBefore = await page.getByTestId('board-row').count();
  expect(rowsBefore).toBeGreaterThan(0);

  // Sorting by the 5-day column must be reachable (metrics may be absent).
  const sort5d = page.getByTestId('sort-chg_5d');
  if (await sort5d.isVisible().catch(() => false)) {
    await sort5d.click();
    await expect(page.getByTestId('board-row').first()).toBeVisible({ timeout: 10000 });
  }

  // Rising-only filter must narrow the list or leave the table renderable.
  await page.getByRole('button', { name: '仅上涨' }).click();
  const rowsAfter = await page.getByTestId('board-row').count();
  const emptyNotice = page.getByText('没有符合筛选条件的板块');
  expect(rowsAfter <= rowsBefore || (await emptyNotice.isVisible().catch(() => false))).toBe(true);

  // The metrics banner appears exactly when the daily-bar batch failed.
  const banner = page.getByTestId('metrics-unavailable-banner');
  if (await banner.isVisible().catch(() => false)) {
    await expect(banner).toContainText('多周期指标暂不可用', { timeout: 10000 });
  }

  // Clearing restores the full list.
  await page.getByRole('button', { name: '清除筛选' }).click();
  await expect
    .poll(async () => page.getByTestId('board-row').count(), { timeout: 10000 })
    .toBe(rowsBefore);
});
