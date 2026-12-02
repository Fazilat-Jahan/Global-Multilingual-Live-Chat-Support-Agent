import { expect, test } from "@playwright/test";

/** Spec 18.5: the dashboard can't be framed and isn't indexed. */

test("dashboard responses forbid framing and indexing", async ({ request }) => {
  for (const path of ["/dashboard/login", "/dashboard", "/dashboard/tickets"]) {
    const response = await request.get(path);
    const headers = response.headers();
    expect(headers["content-security-policy"]).toContain("frame-ancestors 'none'");
    expect(headers["x-frame-options"]).toBe("DENY");
    expect(headers["x-robots-tag"]).toContain("noindex");
  }
});

test("a page on another origin cannot frame the dashboard", async ({ page, baseURL }) => {
  await page.route("http://evil.test/", (route) =>
    route.fulfill({ contentType: "text/html", body: `<iframe id="f" src="${baseURL}/dashboard/login"></iframe>` })
  );
  await page.goto("http://evil.test/");
  await page.waitForTimeout(1500);
  const frame = page.frames().find((f) => f !== page.mainFrame());
  const framedLogin = frame ? await frame.locator("text=Sign in to the support dashboard").count() : 0;
  expect(framedLogin).toBe(0);
});

test("unauthenticated dashboard visit goes to the login page", async ({ page }) => {
  await page.goto("/dashboard/tickets");
  await expect(page).toHaveURL(/\/dashboard\/login\?next=%2Fdashboard%2Ftickets/);
});
