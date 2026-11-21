/**
 * Integration test: the `call` subcommand — the no-MCP shell escape hatch.
 *
 * Runs the real bundle in short-lived processes and asserts what a shell-only
 * caller actually gets: the JSON envelope on stdout, the exit codes, the
 * entry-layer refusal of input tools, and the cross-process grant chain
 * (request_access in one process → screenshot-able allowlist in the next).
 *
 * Injects NO input and touches NO user window. The screenshot-capable cases
 * take the desktop session lock briefly, so a concurrently running agent
 * session makes them skip rather than fail. Grant state is redirected to
 * %TEMP% via COMPUTER_USE_GRANT_FILE so the developer's real grants.json is
 * never written or cleared.
 */

import { test, after } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const cliPath = path.join(root, "project", "dist", "cli.js");
const distGrantStore = path.join(
  root,
  "project",
  "dist",
  "computer-use",
  "grantStore.js",
);

const scratch = mkdtempSync(path.join(tmpdir(), "cu-cli-test-"));
after(() => rmSync(scratch, { recursive: true, force: true }));

const grantFileFor = (name) => path.join(scratch, `${name}.json`);

function runCall(args, grantFile, extraEnv = {}) {
  return spawnSync(process.execPath, [cliPath, "call", ...args], {
    encoding: "utf8",
    timeout: 180000,
    env: {
      ...process.env,
      COMPUTER_USE_GRANT_FILE: grantFile,
      ...extraEnv,
    },
  });
}

/** Another agent session owns the desktop — report skip, not failure. */
const isLockHeld = (result) =>
  /already in use by another session/.test(result.stdout + result.stderr);

const parseEnvelope = (result) => JSON.parse(result.stdout);
const firstText = (env) => env.content[0]?.text ?? "";
const lastBlockText = (env) => env.content.at(-1)?.text ?? "";

// ─── Entry layer: refusals that must never reach the runtime ──────────────

test("a non-whitelisted tool is refused before any runtime exists", () => {
  const result = runCall(["left_click"], grantFileFor("refuse.json"));
  assert.equal(result.status, 1);
  // No half output: refusals live on stderr, stdout stays empty.
  assert.equal(result.stdout, "");
  assert.match(result.stderr, /not available over the CLI/);
  assert.match(result.stderr, /request_access/);
});

test("--args with invalid JSON fails cleanly", () => {
  const result = runCall(
    ["list_granted_applications", "--args", "{nope"],
    grantFileFor("badargs.json"),
  );
  assert.equal(result.status, 1);
  assert.equal(result.stdout, "");
  assert.match(result.stderr, /--args is not valid JSON/);
});

test("no tool name prints usage on stderr", () => {
  const result = runCall([], grantFileFor("usage.json"));
  assert.equal(result.status, 1);
  assert.equal(result.stdout, "");
  assert.match(result.stderr, /usage:/);
});

// ─── Empty-allowlist behaviour ─────────────────────────────────────────────

test("list_granted_applications prints a JSON envelope ending with [COORD FRAME]", (t) => {
  const result = runCall(
    ["list_granted_applications"],
    grantFileFor("empty.json"),
  );
  if (isLockHeld(result)) {
    t.skip("desktop lock held by another agent session");
    return;
  }
  assert.equal(result.status, 0, result.stderr);
  const envelope = parseEnvelope(result);
  assert.equal(envelope.isError, false);
  const payload = JSON.parse(firstText(envelope));
  assert.deepEqual(payload.allowedApps, []);
  assert.match(lastBlockText(envelope), /^\[COORD FRAME\]/);
});

test("screenshot on an empty allowlist fails with exit code 1 and guidance", (t) => {
  const result = runCall(["screenshot"], grantFileFor("shot-empty.json"));
  if (isLockHeld(result)) {
    t.skip("desktop lock held by another agent session");
    return;
  }
  assert.equal(result.status, 1);
  const envelope = parseEnvelope(result);
  assert.equal(envelope.isError, true);
  assert.match(firstText(envelope), /request_access/);
  assert.match(lastBlockText(envelope), /^\[COORD FRAME\]/);
});

// ─── Cross-process grant chain (the reason grants.json exists) ────────────

test("grants written by one CLI process are visible to the next", (t) => {
  const grants = grantFileFor("cross.json");
  const request = runCall(
    [
      "request_access",
      "--apps",
      "Windows PowerShell",
      "--reason",
      "cli test: cross-process grant",
    ],
    grants,
  );
  if (isLockHeld(request)) {
    t.skip("desktop lock held by another agent session");
    return;
  }
  assert.equal(request.status, 0, request.stdout + request.stderr);
  const requestPayload = JSON.parse(firstText(parseEnvelope(request)));
  if ((requestPayload.granted ?? []).length === 0) {
    t.skip("Windows PowerShell not resolvable on this machine");
    return;
  }

  assert.ok(existsSync(grants), "request_access must persist grants.json");
  const list = runCall(["list_granted_applications"], grants);
  assert.equal(list.status, 0, list.stderr);
  const payload = JSON.parse(firstText(parseEnvelope(list)));
  assert.ok(
    payload.allowedApps.some((app) => /powershell/i.test(app.displayName)),
    `expected a PowerShell grant, got: ${JSON.stringify(payload.allowedApps)}`,
  );
});

test("screenshot --save-to-disk prints a real JPG path and no base64", async (t) => {
  const grants = grantFileFor("cross.json");
  if (!existsSync(grants)) {
    t.skip("cross-process grant test did not run");
    return;
  }
  const result = runCall(["screenshot", "--save-to-disk"], grants);
  if (isLockHeld(result)) {
    t.skip("desktop lock held by another agent session");
    return;
  }
  assert.equal(result.status, 0, result.stdout + result.stderr);
  const envelope = parseEnvelope(result);
  assert.equal(envelope.isError, false);
  assert.match(lastBlockText(envelope), /^\[COORD FRAME\]/);

  // The save note carries the absolute path; the file itself must exist and
  // be a plausible JPEG. stdout must NOT carry the base64 — that is the
  // whole point of the envelope + save_to_disk degradation path.
  const savedText = envelope.content
    .map((block) => block.text ?? "")
    .find((text) => /Saved the image to/.test(text));
  assert.ok(savedText, `no save note in: ${result.stdout.slice(0, 500)}`);
  const savedPath = savedText.match(/Saved the image to (.+?\.jpg)/)?.[1];
  assert.ok(savedPath, `no path in: ${savedText}`);
  assert.ok(existsSync(savedPath), `${savedPath} does not exist`);
  assert.ok(statSync(savedPath).size > 1000, `${savedPath} is implausibly small`);
  const head = readFileSync(savedPath).subarray(0, 3);
  assert.equal(head[0], 0xff, "not a JPEG");
  assert.equal(head[1], 0xd8, "not a JPEG");

  assert.ok(
    !/[A-Za-z0-9+/]{1000}/.test(result.stdout),
    "stdout leaked a long base64 run",
  );
  rmSync(savedPath, { force: true });
});

// ─── grantStore: TTL + round trip (in-process, against the built dist) ────

test("grantStore: round trip, overwrite, malformed and expired files", async (t) => {
  // Absolute Windows paths need a file:// URL for dynamic import.
  const { loadGrantSeed, saveGrantSeed } = await import(pathToFileURL(distGrantStore).href);
  const file = grantFileFor("store.json");
  const prevFile = process.env.COMPUTER_USE_GRANT_FILE;
  const prevTtl = process.env.COMPUTER_USE_GRANT_TTL_SECS;
  process.env.COMPUTER_USE_GRANT_FILE = file;
  t.after(() => {
    if (prevFile === undefined) delete process.env.COMPUTER_USE_GRANT_FILE;
    else process.env.COMPUTER_USE_GRANT_FILE = prevFile;
    if (prevTtl === undefined) delete process.env.COMPUTER_USE_GRANT_TTL_SECS;
    else process.env.COMPUTER_USE_GRANT_TTL_SECS = prevTtl;
  });

  const app = {
    bundleId: "c:\\windows\\system32\\notepad.exe",
    displayName: "Notepad",
    grantedAt: 1,
    tier: "full",
  };

  assert.equal(await loadGrantSeed(), undefined, "missing file → no seed");

  await saveGrantSeed([app], { clipboardRead: true, clipboardWrite: false, systemKeyCombos: false });
  const seed = await loadGrantSeed();
  assert.equal(seed.allowedApps.length, 1);
  assert.equal(seed.allowedApps[0].bundleId, app.bundleId);
  assert.equal(seed.allowedApps[0].tier, "full");
  assert.equal(seed.grantFlags.clipboardRead, true);
  assert.equal(seed.grantFlags.clipboardWrite, false);

  // One writer, whole-file replace: a second save is an overwrite, not a
  // merge, and must leave a parseable file behind.
  await saveGrantSeed([{ ...app, displayName: "Notepad2" }], {
    clipboardRead: false,
    clipboardWrite: false,
    systemKeyCombos: false,
  });
  const seed2 = await loadGrantSeed();
  assert.equal(seed2.allowedApps.length, 1);
  assert.equal(seed2.allowedApps[0].displayName, "Notepad2");

  writeFileSync(file, "{corrupt");
  assert.equal(await loadGrantSeed(), undefined, "malformed JSON → no seed");

  writeFileSync(
    file,
    JSON.stringify({ version: 2, grantedAt: Date.now(), apps: [], flags: {} }),
  );
  assert.equal(await loadGrantSeed(), undefined, "unknown version → no seed");

  // TTL: a file older than the default 30 minutes is an empty allowlist.
  const stale = {
    version: 1,
    grantedAt: Date.now() - 31 * 60 * 1000,
    apps: [app],
    flags: {},
  };
  writeFileSync(file, JSON.stringify(stale));
  assert.equal(await loadGrantSeed(), undefined, "stale grant → no seed");

  process.env.COMPUTER_USE_GRANT_TTL_SECS = "0";
  const seed3 = await loadGrantSeed();
  assert.equal(seed3.allowedApps.length, 1, "TTL=0 disables expiry");
});

test("background mode refuses capture until a window is selected", (t) => {
  // COMPUTER_USE_BACKGROUND=1 routes input/capture to the bound window. With
  // something granted but nothing bound, screenshot must fail with guidance
  // instead of touching the user's screen — the background branch end to end,
  // without touching any real window.
  const grants = grantFileFor("bg.json");
  const request = runCall(
    [
      "request_access",
      "--apps",
      "Windows PowerShell",
      "--reason",
      "cli test: background no-target error",
    ],
    grants,
  );
  if (isLockHeld(request)) {
    t.skip("desktop lock held by another agent session");
    return;
  }
  assert.equal(request.status, 0, request.stdout + request.stderr);

  const result = runCall(["screenshot"], grants, { COMPUTER_USE_BACKGROUND: "1" });
  if (isLockHeld(result)) {
    t.skip("desktop lock held by another agent session");
    return;
  }
  assert.equal(result.status, 1);
  const envelope = parseEnvelope(result);
  assert.equal(envelope.isError, true);
  assert.match(firstText(envelope), /No target window is selected/);
  assert.match(firstText(envelope), /open_application/);
  assert.match(lastBlockText(envelope), /^\[COORD FRAME\]/);
});
