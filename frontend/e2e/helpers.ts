import { expect, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

// Seeded by e2e/seed.py (test-only account on a throwaway database).
export const E2E_USERNAME = "e2e";
export const E2E_PASSWORD = "e2e-password";

export function seedIds(): { tallId: number; cloneSourceId: number } {
  const file = path.resolve(process.cwd(), "e2e", ".tmp", "seed.json");
  return JSON.parse(fs.readFileSync(file, "utf-8"));
}

export async function login(page: Page) {
  await page.goto("/login");
  await page.fill("input[name='username'], input[type='text']", E2E_USERNAME);
  await page.fill("input[type='password']", E2E_PASSWORD);
  await page.click("button[type='submit']");
  // Dashboard is ready once the quick-invoice FAB is rendered.
  await expect(page.locator("button[title='فاکتور سریع']")).toBeVisible({
    timeout: 20_000,
  });
}

// The web app keeps its access token in memory only (issue #38), so
// there is no cookie to borrow here. This helper instead logs in
// directly against the token endpoint — without X-Client-Type: web,
// i.e. the extension flow — which returns the access token in the body.
const accessByPage = new WeakMap<Page, Promise<string>>();

function extensionAccess(page: Page): Promise<string> {
  let pending = accessByPage.get(page);
  if (!pending) {
    pending = (async () => {
      const res = await page.request.post("/api/token/", {
        data: { username: E2E_USERNAME, password: E2E_PASSWORD },
      });
      expect(res.ok(), "extension-style login for apiGet").toBeTruthy();
      const body = await res.json();
      expect(body.access, "access token from login").toBeTruthy();
      return body.access as string;
    })();
    accessByPage.set(page, pending);
  }
  return pending;
}

export async function apiGet(page: Page, pathName: string) {
  const access = await extensionAccess(page);
  const res = await page.request.get(pathName, {
    headers: {
      Authorization: `Bearer ${access}`,
      "X-Client-Type": "extension",
    },
  });
  expect(res.ok(), `GET ${pathName}`).toBeTruthy();
  return res.json();
}
