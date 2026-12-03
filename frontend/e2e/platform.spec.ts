import crypto from "node:crypto";
import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const env = fs.readFileSync(new URL("../../.env", import.meta.url), "utf8");
const password = /^SEED_ADMIN_PASSWORD=(.+)$/m.exec(env)![1];
const tag = Date.now().toString(36);
async function signIn(page: Page, who = "admin") {
  await page.goto("/sign-in");
  await page.getByLabel("Work email").fill(`${who}@halden.example.com`);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Halden Systems" })).toBeVisible();
}
test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  (page as any).errors = errors;
});
test.afterEach(async ({ page }) => { expect((page as any).errors).toEqual([]); });

test("registration creates an isolated workspace", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByRole("button", { name: "Create a workspace" }).first().click();
  await page.getByLabel("Organization").fill(`E2E ${tag}`);
  await page.getByLabel("Your name").fill("E2E Admin");
  await page.getByLabel("Work email").fill(`e2e-${tag}@example.com`);
  await page.getByLabel("Password").fill("E2e-Passw0rd-long");
  await page.getByRole("button", { name: "Create workspace" }).click();
  await expect(page.getByRole("heading", { name: `E2E ${tag}` })).toBeVisible();
  await page.goto("/agents");
  await expect(page.getByText("No agents here yet.")).toBeVisible(); // none of the demo tenant's agents
});

/** The code an authenticator app would show (RFC 6238). `step` picks a neighbouring 30-second window. */
function totp(secret: string, step = 0) {
  const bits = [...secret].map((c) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const key = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const at = Buffer.alloc(8);
  at.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000) + step));
  const h = crypto.createHmac("sha1", key).update(at).digest();
  return String((h.readUInt32BE(h[19] & 15) & 0x7fffffff) % 1e6).padStart(6, "0");
}
async function workspace(page: Page, name: string) {
  const email = `${name}-${tag}@example.com`;
  await page.goto("/sign-in");
  await page.getByRole("button", { name: "Create a workspace" }).first().click();
  await page.getByLabel("Organization").fill(`E2E ${name} ${tag}`);
  await page.getByLabel("Your name").fill("E2E Admin");
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password").fill("E2e-Passw0rd-long");
  await page.getByRole("button", { name: "Create workspace" }).click();
  await expect(page.getByRole("heading", { name: `E2E ${name} ${tag}` })).toBeVisible();
  return email;
}
async function passwordSignIn(page: Page, email: string, pass = "E2e-Passw0rd-long") {
  await page.goto("/sign-in");
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password").fill(pass);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}
async function enterSecret(page: Page) {
  await page.getByText("Enter the key by hand").click();
  const secret = (await page.locator("pre").first().innerText()).replace(/\s/g, "");
  await page.getByLabel("Six-digit code").fill(totp(secret));
  await page.getByRole("button", { name: "Turn on", exact: true }).last().click();
  return secret;
}

test("two-step sign-in, invitation and a required policy", async ({ page, browser }) => {
  const email = await workspace(page, "mfa");
  await page.goto("/settings");
  await page.getByRole("tab", { name: "Security" }).click();
  await page.getByRole("button", { name: "Turn on" }).click();
  await page.getByLabel("Your password").fill("E2e-Passw0rd-long");
  await page.getByRole("button", { name: "Continue" }).click();
  const secret = await enterSecret(page);
  await expect(page.getByText("Save your recovery codes")).toBeVisible();
  const recovery = (await page.locator("pre span").first().innerText()).trim();
  await page.getByRole("button", { name: "I have saved them" }).click();
  await expect(page.getByText("10 of 10 recovery codes left")).toBeVisible();

  await page.getByRole("tab", { name: "General" }).click();
  await page.getByLabel("Require two-step sign-in for").selectOption("everyone");
  await expect(page.getByText("Saved")).toBeVisible();
  await page.goto("/users");
  await page.getByRole("button", { name: "Invite" }).click();
  await page.getByRole("dialog").getByLabel("Email").fill(`guest-${tag}@example.com`);
  await page.getByRole("dialog").getByLabel("Name").fill("Guest");
  await page.getByRole("dialog").getByRole("button", { name: "Invite" }).click();
  await expect(page.getByText("nothing was sent")).toBeVisible(); // email is not configured, and the page says so
  const link = new URL((await page.getByRole("dialog").locator("pre").innerText()).trim());

  const guest = await (await browser.newContext()).newPage();
  await guest.goto(`/accept-invite${link.hash}`);
  await expect(guest.getByRole("heading", { name: `Join E2E mfa ${tag}` })).toBeVisible();
  expect(guest.url()).not.toContain("token");
  await guest.getByLabel("Choose a password").fill("Guest-Passw0rd-long");
  await guest.getByRole("button", { name: "Join" }).click();
  await expect(guest.getByRole("heading", { name: "Set up two-step sign-in" })).toBeVisible();
  await enterSecret(guest);
  await guest.getByRole("button", { name: "I have saved them" }).click();
  await expect(guest.getByRole("heading", { name: `E2E mfa ${tag}` })).toBeVisible();
  await guest.goto(`/accept-invite${link.hash}`);
  await expect(guest.getByText("no longer valid")).toBeVisible();

  const again = await (await browser.newContext()).newPage();
  await passwordSignIn(again, email);
  await again.getByLabel("Six-digit code").fill("000000");
  await again.getByRole("button", { name: "Continue" }).click();
  await expect(again.getByRole("alert")).toContainText("not right");
  await again.getByLabel("Six-digit code").fill(totp(secret, 1));
  await again.getByRole("button", { name: "Continue" }).click();
  await expect(again.getByRole("heading", { name: `E2E mfa ${tag}` })).toBeVisible();
  const third = await (await browser.newContext()).newPage();
  await passwordSignIn(third, email);
  await third.getByRole("button", { name: "Use a recovery code" }).click();
  await third.getByLabel("Recovery code").fill(recovery);
  await third.getByRole("button", { name: "Continue" }).click();
  await expect(third.getByRole("heading", { name: `E2E mfa ${tag}` })).toBeVisible();
});

test("a budget stops spending and says why", async ({ page }) => {
  await workspace(page, "budget");
  await page.goto("/budgets");
  await expect(page.getByText("No limits are set")).toBeVisible();
  await page.getByRole("button", { name: "New budget" }).click();
  const d = page.getByRole("dialog");
  await d.getByLabel("Name").fill("Trial");
  await d.getByLabel("Token limit").fill("300");
  await d.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Within limit")).toBeVisible();
  await page.goto("/agents");
  await page.getByRole("button", { name: "New agent" }).click();
  const a = page.getByRole("dialog");
  await a.getByLabel("Name").fill("Spender");
  await a.getByLabel("What it does").fill("Spends");
  await a.getByLabel("Model").selectOption("test-engine");
  await a.getByLabel("Instructions").fill("Answer.");
  await a.getByRole("button", { name: "Create agent" }).click();
  await page.getByRole("link", { name: "Open in playground" }).click();
  await page.getByLabel("Message").fill("hello there");
  await page.getByLabel("Send").click();
  await expect(page.getByText(/too little left for this request|is used up/).first()).toBeVisible();
  await page.goto("/budgets");
  await expect(page.getByText(/[1-9]\d* refused/)).toBeVisible();
});

test("a restricted document stays hidden from a colleague and its administrator", async ({ page, browser }) => {
  await signIn(page, "engineer");
  await page.goto("/knowledge");
  await page.getByRole("switch", { name: /Keep new documents private/ }).click();
  const name = `private-${tag}.md`;
  await page.locator("input[type=file]").setInputFiles({ name, mimeType: "text/markdown", buffer: Buffer.from(`# Private ${tag}\n\nThe codename for the ${tag} programme is Zanzibar and it starts in March.`) });
  const row = page.getByRole("row").filter({ hasText: name });
  await expect(row.getByText("Ready")).toBeVisible({ timeout: 60000 });
  await expect(row.getByText("Restricted")).toBeVisible();
  const other = await (await browser.newContext()).newPage();
  await signIn(other, "analyst");
  await other.goto("/knowledge");
  await expect(other.getByText("documents,").first()).toBeVisible();
  await expect(other.getByText(name)).toHaveCount(0);
  await other.getByLabel("Question").fill(`What is the codename for the ${tag} programme?`);
  await other.getByLabel("Search passages only").click();
  await expect(other.getByText(/passages in/)).toBeVisible();
  await expect(other.getByText("Zanzibar")).toHaveCount(0);
  const admin = await (await browser.newContext()).newPage();
  await signIn(admin);
  await admin.goto("/knowledge");
  await expect(admin.getByRole("row").filter({ hasText: name }).getByText("You cannot read this")).toBeVisible();

  await row.getByLabel(`Who can read ${name}`).click();
  await page.getByLabel("Add a person, team or role").selectOption({ label: "Analyst" });
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Access saved")).toBeVisible();
  await other.getByLabel("Search passages only").click();
  await expect(other.getByText("Zanzibar").first()).toBeVisible();
  await row.getByLabel(`Delete ${name}`).click();
  await expect(page.getByText("Document deleted")).toBeVisible();
});

test("wrong password is refused and a reload keeps the session", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Work email").fill("admin@halden.example.com");
  await page.getByLabel("Password").fill("not-the-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("incorrect");
  await signIn(page);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Halden Systems" })).toBeVisible();
});

test("create, version, run and trace an agent", async ({ page }) => {
  await signIn(page);
  await page.goto("/agents");
  await page.getByRole("button", { name: "New agent" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill(`Calc ${tag}`);
  await dialog.getByLabel("What it does").fill("Calculates");
  await dialog.getByLabel("Model").selectOption("test-engine");
  await dialog.getByLabel("Instructions").fill("Use the tool.");
  await dialog.getByRole("button", { name: "Create agent" }).click();
  await expect(page.getByRole("heading", { name: `Calc ${tag}` })).toBeVisible();
  await page.getByRole("button", { name: "calculate", exact: true }).first().click();
  await page.getByLabel("Retrieval").selectOption("never");
  await page.getByPlaceholder("What changed, and why").fill("Added calculator");
  await page.getByRole("button", { name: "Save as new version" }).click();
  await expect(page.getByText("Saved as version 2")).toBeVisible();
  await page.getByRole("link", { name: "Open in playground" }).click();
  await page.getByLabel("Message").fill('calculate "21*2"');
  await page.getByLabel("Send").click();
  await expect(page.getByText(/"result": 42/).first()).toBeVisible();
  await expect(page.getByText("Rule-based test engine, not a language model")).toBeVisible();
  await page.getByRole("link", { name: "Trace", exact: true }).click();
  await expect(page.getByText("tool calculate")).toBeVisible();
  await expect(page.getByText("model test-engine").first()).toBeVisible();
});

test("upload a document and retrieve from it", async ({ page }) => {
  await signIn(page);
  await page.goto("/knowledge");
  await expect(page.getByText("atlas-decision-record.md")).toBeVisible();
  await page.locator("input[type=file]").setInputFiles({ name: `note-${tag}.txt`, mimeType: "text/plain", buffer: Buffer.from(`The ${tag} launch window opens on 14 March at the Osprey site.`) });
  const row = page.getByRole("row").filter({ hasText: `note-${tag}.txt` });
  await expect(row.getByText("Ready")).toBeVisible({ timeout: 90_000 });
  await page.getByLabel("Question").fill(`When does the ${tag} launch window open?`);
  await page.getByLabel("Search passages only").click();
  await expect(page.getByText("14 March at the Osprey site").first()).toBeVisible({ timeout: 60_000 });
  await row.getByLabel(`Delete note-${tag}.txt`).click();
  await expect(row).toHaveCount(0);
});

test("SQL runs read-only, writes are refused", async ({ page }) => {
  await signIn(page);
  await page.goto("/analytics");
  await page.getByRole("tab", { name: "Write SQL" }).click();
  await page.getByRole("button", { name: "Run read-only" }).click();
  await expect(page.getByText("How this was answered")).toBeVisible();
  await expect(page.getByText("Calculated").first()).toBeVisible();
  await page.getByRole("button", { name: "Evidence" }).first().click();
  await expect(page.getByRole("dialog")).toContainText("customers");
  await page.keyboard.press("Escape");
  await page.getByLabel("SQL", { exact: true }).fill("DELETE FROM orders");
  await page.getByRole("button", { name: "Run read-only" }).click();
  await expect(page.getByText("Only SELECT queries are allowed").first()).toBeVisible();
});

test("natural language becomes SQL (real model)", async ({ page }) => {
  test.skip(!process.env.LIVE, "needs a real language model: LIVE=1");
  test.setTimeout(900_000);
  await signIn(page);
  await page.goto("/analytics");
  await page.getByLabel("Question").fill("Show the top 10 products by revenue for the previous quarter.");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText("10 rows").first()).toBeVisible({ timeout: 800_000 });
});

test("the workflow builder validates as you build", async ({ page }) => {
  await signIn(page);
  await page.goto("/workflows");
  await page.getByRole("button", { name: "New workflow" }).click();
  await page.getByLabel("Name").fill(`Flow ${tag}`);
  await page.getByRole("button", { name: "Create and open" }).click();
  await page.getByRole("button", { name: "Approval", exact: true }).click();
  await expect(page.getByText(/cannot be reached|not connected/).first()).toBeVisible(); // validated as you build
  await page.getByRole("button", { name: "Remove node" }).click();
  await expect(page.getByText("Valid", { exact: true })).toBeVisible();
  await page.goto("/workflows");
  await page.getByRole("link", { name: /Research, approve, publish/ }).first().click();
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("Request");
});

test("evaluation produces measured retrieval quality", async ({ page }) => {
  await signIn(page);
  await page.goto("/evaluation");
  await page.getByRole("button", { name: "Run evaluation" }).click();
  const d = page.getByRole("dialog");
  await d.getByLabel("Dataset").selectOption({ label: "Retrieval benchmark (retrieval)" });
  await d.getByLabel("Name").fill(`Retrieval ${tag}`);
  await d.getByRole("button", { name: "Start" }).click();
  await page.getByText(`Retrieval ${tag}`).click();
  await expect(page.getByText(/of 16/)).toBeVisible({ timeout: 110_000 });
  await expect(page.getByText("Recall at k").first()).toBeVisible();
});

test("a tool with side effects waits for a person", async ({ page }) => {
  await signIn(page);
  await page.goto("/tools");
  await page.getByText("publish_shared_memory").first().click();
  await page.getByLabel("Arguments").fill(`{"content": "Fact ${tag}"}`);
  await page.getByRole("button", { name: "Run tool" }).click();
  await expect(page.getByText("needs human approval").first()).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goto("/approvals");
  await expect(page.getByText(`Fact ${tag}`)).toBeVisible();
});

test("a viewer sees less and can do less", async ({ page }) => {
  await signIn(page, "viewer");
  await expect(page.getByRole("link", { name: "Users and roles" })).toHaveCount(0);
  await page.goto("/agents");
  await expect(page.getByText("Research Agent")).toBeVisible();
  await expect(page.getByRole("button", { name: "New agent" })).toHaveCount(0);
});

test("audit chain verifies", async ({ page }) => {
  await signIn(page);
  await page.goto("/settings");
  await page.getByRole("tab", { name: "Audit trail" }).click();
  await page.getByRole("button", { name: "Verify chain" }).click();
  await expect(page.getByText(/Intact, \d+ events/)).toBeVisible();
});
