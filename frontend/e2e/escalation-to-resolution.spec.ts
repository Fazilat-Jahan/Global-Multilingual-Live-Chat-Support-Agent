import { expect, test, type Page } from "@playwright/test";

/**
 * Spec 25 Phase 22: a visitor escalates from the widget → staff signs in →
 * assigns → adds a note → resolves → the ticket shows under Resolved.
 *
 * Runs without LLM keys: the backend answers with the translated degraded
 * reply and the widget shows the fallback ticket form (spec 6.1.1), which is
 * the deterministic escalation path.
 */

const ADMIN_EMAIL = "e2e-admin@example.com";
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? "";
const URDU_MESSAGE = "میرا پارسل ٹوٹا ہوا آیا ہے، مدد چاہیے";

async function signIn(page: Page) {
  await page.goto("/dashboard/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /Welcome/ })).toBeVisible();
}

test("widget escalation is worked to resolution in the dashboard", async ({ page, context }) => {
  test.skip(ADMIN_PASSWORD.length < 10, "E2E_ADMIN_PASSWORD not set");
  const customerEmail = `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.com`;

  // --- visitor -------------------------------------------------------------------
  const widget = await context.newPage();
  await widget.goto("/widget");
  const launcher = widget.getByRole("button", { name: "Open support chat" });
  if (await launcher.isVisible()) await launcher.click();
  const input = widget.getByPlaceholder("Type your message...");
  await input.fill(URDU_MESSAGE);
  await input.press("Enter");

  const form = widget.getByRole("form", { name: "Contact support by email" });
  await expect(form).toBeVisible({ timeout: 45_000 });
  await form.getByLabel("Email").fill(customerEmail);
  await form.getByLabel("How can we help?").fill(URDU_MESSAGE);
  await form.getByRole("button", { name: "Send to support" }).click();
  const ticketNumber = (await widget.getByText(/T-\d{6}/).first().textContent())?.match(/T-\d{6}/)?.[0];
  expect(ticketNumber).toBeTruthy();
  await widget.close();

  // --- staff ---------------------------------------------------------------------
  await signIn(page);
  await page.goto(`/dashboard/tickets?q=${encodeURIComponent(customerEmail)}`);
  await page.getByRole("link", { name: ticketNumber! }).first().click();
  await expect(page.getByRole("heading", { name: ticketNumber! })).toBeVisible();

  // RTL: the Urdu customer message renders right-to-left in the transcript.
  const bubble = page.getByText(URDU_MESSAGE, { exact: true }).first();
  await expect(bubble).toBeVisible();
  expect(await bubble.evaluate((el) => el.matches(":dir(rtl)"))).toBe(true);

  await page.getByLabel("Assignee").selectOption({ label: "E2E Admin" });
  await expect(page.getByText("Assignee changed")).toBeVisible();
  await page.getByLabel("Add a note").fill("Called the courier; replacement on its way.");
  await page.getByRole("button", { name: "Add note" }).click();
  await expect(page.getByText("Called the courier; replacement on its way.")).toBeVisible();
  await page.getByLabel("Status").selectOption("RESOLVED");
  await expect(page.locator("header").getByText("resolved", { exact: true })).toBeVisible();

  await page.goto("/dashboard/tickets?status=RESOLVED&q=" + encodeURIComponent(customerEmail));
  await expect(page.getByRole("link", { name: ticketNumber! }).first()).toBeVisible();
});
