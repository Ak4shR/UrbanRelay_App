import { expect, test } from "@playwright/test";

const ticket = (page: import("@playwright/test").Page) => page.locator("[data-ticket]").first();

test.beforeEach(async ({ page }) => {
  await page.goto("/#try");
  await expect(page.getByRole("radio", { name: "Try it yourself" })).toHaveAttribute("aria-checked", "true");
  await expect(page.getByText("Agents run in your browser on their rules")).toBeVisible();
});

test("a citizen report goes from intake to supervisor approval to repair", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));

  await page.getByRole("radio", { name: "4×" }).click();
  await page.getByRole("button", { name: "Report a fault" }).first().click();
  await page.locator('[data-scenario="water-main"]').click();

  await expect(page.getByRole("tab", { name: /My requests/ })).toHaveAttribute("aria-selected", "true");
  await expect(ticket(page)).toHaveAttribute("data-stage", "awaiting_approval", { timeout: 60_000 });
  await expect(ticket(page)).toContainText("Water main and hydrant");

  await page.getByRole("tab", { name: /Approvals/ }).click();
  await expect(page.getByText("You are the supervisor")).toBeVisible();
  await page.getByRole("button", { name: /Send 1 decision/ }).click();

  await page.getByRole("tab", { name: /My requests/ }).click();
  await expect(ticket(page)).toHaveAttribute("data-stage", /en_route|on_site|repaired/);
  await expect(ticket(page)).toHaveAttribute("data-stage", "repaired", { timeout: 60_000 });

  await page.getByRole("tab", { name: "Decisions" }).click();
  await expect(page.locator(".feed__item").first()).toBeVisible();
  expect(errors.filter((e) => !/webgl|luma|deck|maplibre/i.test(e))).toEqual([]);
});

test("three neighbours reporting one pothole become one job", async ({ page }) => {
  await page.getByRole("radio", { name: "4×" }).click();
  await page.getByRole("button", { name: "Report a fault" }).first().click();
  await page.locator('[data-scenario="pothole-neighbours"]').click();
  await expect(page.locator("[data-ticket]")).toHaveCount(3);
  await expect(page.locator("[data-ticket]").first()).toContainText("one of 3 reports", { timeout: 60_000 });
  await page.getByRole("tab", { name: /Orders/ }).click();
  await expect(page.locator(".order")).toHaveCount(1);
});

test("a report that is not a fault is turned away with a reason", async ({ page }) => {
  await page.getByRole("button", { name: "Report a fault" }).first().click();
  await page.locator('[data-scenario="not-a-fault"]').click();
  await expect(ticket(page)).toHaveAttribute("data-stage", "rejected", { timeout: 30_000 });
  await expect(ticket(page)).toContainText("Say what is broken");
});

test("the intake preview reads the description as you type", async ({ page }) => {
  await page.getByRole("button", { name: "Report a fault" }).first().click();
  await page.getByLabel("What is wrong?").fill("Traffic lights are dark at the junction");
  await expect(page.locator(".detect")).toContainText("Traffic signal");
  await expect(page.locator(".detect")).toContainText("Signal outage");
  await expect(page.getByRole("button", { name: "Send report" })).toBeDisabled(); // no pin yet
});

test("the recorded run is still one click away", async ({ page }) => {
  await page.getByRole("radio", { name: "Watch a recorded run" }).click();
  await expect(page.getByRole("group", { name: "Replay controls" })).toBeVisible();
  await expect(page.locator(".feed__item").first()).toBeVisible({ timeout: 30_000 });
});

test("an open manhole next to a school is raised to P1 by the critic", async ({ page }) => {
  await page.getByRole("button", { name: "Report a fault" }).first().click();
  await page.locator('[data-scenario="manhole-school"]').click();
  await expect(ticket(page)).toHaveAttribute("data-stage", "awaiting_approval", { timeout: 60_000 });
  await expect(ticket(page)).toContainText("P1");
  await ticket(page).getByRole("button", { name: "Show on map" }).click();
  const drawer = page.locator(".drawer");
  await expect(drawer).toContainText("Stuyvesant High School");
  await expect(drawer).toContainText("Revised from P2 to P1");
  await expect(drawer).toContainText("OPEN MANHOLE");
  await expect(drawer).not.toContainText("P2 dispatch"); // the superseded proposal is gone
});
