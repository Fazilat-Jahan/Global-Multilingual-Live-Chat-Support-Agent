import { expect, test } from "@playwright/test";

/** Spec 25 Phase 22: every dashboard page is usable at 375 px (and desktop). */

const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? "";
const PAGES: { path: string; heading: RegExp }[] = [
  { path: "/dashboard", heading: /Welcome/ },
  { path: "/dashboard/tickets", heading: /^Tickets$/ },
  { path: "/dashboard/conversations", heading: /^Conversations$/ },
  { path: "/dashboard/team", heading: /^Team$/ },
  { path: "/dashboard/account", heading: /^Account$/ },
];

test("every dashboard page renders without horizontal overflow", async ({ page }) => {
  test.skip(ADMIN_PASSWORD.length < 10, "E2E_ADMIN_PASSWORD not set");
  await page.goto("/dashboard/login");
  await page.getByLabel("Email").fill("e2e-admin@example.com");
  await page.getByLabel("Password").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /Welcome/ })).toBeVisible();

  for (const { path, heading } of PAGES) {
    await page.goto(path);
    await expect(page.getByRole("heading", { name: heading, level: 1 })).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow, `${path} overflows horizontally by ${overflow}px`).toBeLessThanOrEqual(1);
  }
  // Navigation is reachable on small screens (menu toggle) and on desktop (sidebar).
  const menu = page.getByRole("button", { name: "Menu" });
  if (await menu.isVisible()) await menu.click();
  await expect(page.getByRole("navigation", { name: "Dashboard" }).getByRole("link", { name: "Tickets" })).toBeVisible();
});
