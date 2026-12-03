/**
 * Pure-logic tests for the vendored MCP layer. Run against the built output, so
 * `npm run build` must have happened first (scripts/run_tests.py does that).
 *
 *     node --test scripts/tests/
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { resolveGrantedApp, _test } from "../../project/dist/vendor/computer-use-mcp/toolCalls.js";
import { getDeniedCategoryForApp } from "../../project/dist/vendor/computer-use-mcp/deniedApps.js";
import {
  COORD_MONITOR_DISCLAIMER,
  coordinateReminder,
  validateModelCoordinateFrame,
} from "../../project/dist/vendor/computer-use-mcp/coordinateFrame.js";
import {
  API_RESIZE_PARAMS,
  targetImageSize,
} from "../../project/dist/vendor/computer-use-mcp/imageResize.js";
import {
  getChicagoCoordinateMode,
  getCoordinateGridEnabled,
} from "../../project/dist/computer-use/gates.js";
import { finalizeToolResult } from "../../project/dist/runtime.js";
import { buildComputerUseTools } from "../../project/dist/vendor/computer-use-mcp/tools.js";
import { venvCreationFailure } from "../../project/dist/computer-use/pythonBridge.js";
import { execFileNoThrow } from "../../project/dist/lib/execFileNoThrow.js";

const grant = (displayName, bundleId, tier = "full") => ({
  displayName,
  bundleId,
  tier,
  grantedAt: 0,
});

const NOTEPAD = grant("Notepad", "c:\\program files\\windowsapps\\notepad.exe");
const NPP = grant("Notepad++ (64-bit x64)", "c:\\apps\\notepad++\\notepad++.exe");
const PS5 = grant("Windows PowerShell", "c:\\windows\\system32\\windowspowershell\\v1.0\\powershell.exe", "click");
const PS7 = grant("PowerShell 7", "c:\\program files\\powershell\\7\\pwsh.exe", "click");

test("exact display name wins over any loose candidate", () => {
  const r = resolveGrantedApp("Notepad", [NPP, NOTEPAD]);
  assert.equal(r.kind, "ok");
  assert.equal(r.grant.displayName, "Notepad");
});

test("loose match: the name passed to request_access resolves again", () => {
  // Regression: open_application used to require an exact display name, so
  // `Notepad++` was rejected as "not granted" while `request_access` had
  // accepted it — and the advice to re-run request_access looped the model.
  const r = resolveGrantedApp("Notepad++", [NPP]);
  assert.equal(r.kind, "ok");
  assert.equal(r.grant.bundleId, NPP.bundleId);
});

test("reverse containment is gone: Notepad++ must not also match Notepad", () => {
  // This is the bug the first version of the loose match introduced — it made a
  // unique answer into a false ambiguity.
  const r = resolveGrantedApp("Notepad++", [NOTEPAD, NPP]);
  assert.equal(r.kind, "ok");
  assert.equal(r.grant.bundleId, NPP.bundleId);
});

test("genuine ambiguity is refused, never guessed", () => {
  const r = resolveGrantedApp("PowerShell", [PS5, PS7]);
  assert.equal(r.kind, "ambiguous");
  assert.equal(r.grants.length, 2);
});

test("executable-name stem resolves to the grant", () => {
  const r = resolveGrantedApp("pwsh", [PS5, PS7]);
  assert.equal(r.kind, "ok");
  assert.equal(r.grant.displayName, "PowerShell 7");
});

test("unknown name with a non-empty allowlist is `none`, not ambiguous", () => {
  const r = resolveGrantedApp("DefinitelyNotInstalled", [NPP]);
  assert.equal(r.kind, "none");
});

test("empty allowlist resolves to none", () => {
  assert.equal(resolveGrantedApp("Notepad", []).kind, "none");
});

test("bundleId passthrough works only for a granted bundleId", () => {
  const hit = resolveGrantedApp(NPP.bundleId, [NPP]);
  assert.equal(hit.kind, "ok");
  assert.equal(hit.grant.bundleId, NPP.bundleId);
  assert.equal(resolveGrantedApp("c:\\other\\app.exe", [NPP]).kind, "none");
});

test("matching is case-insensitive", () => {
  assert.equal(resolveGrantedApp("nOtEpAd++", [NPP]).kind, "ok");
});

test("console hosts categorize as terminal — tier click, never full", () => {
  // conhost's display name is "Console Window Host", which contains no
  // "terminal" substring. Uncategorized it lands on the default tier = full
  // keyboard into a shell.
  const cases = [
    ["c:\\windows\\system32\\conhost.exe", "Console Window Host"],
    ["c:\\windows\\system32\\conhost.exe", "conhost"],
    ["c:\\program files\\windowsapps\\microsoft.windowsterminal_1.24_x64__8wekyb3d8bbwe\\windowsterminal.exe", "Windows Terminal Host"],
    ["c:\\windows\\system32\\windowspowershell\\v1.0\\powershell.exe", "Windows PowerShell"],
  ];
  for (const [bundleId, displayName] of cases) {
    assert.equal(getDeniedCategoryForApp(bundleId, displayName), "terminal", displayName);
  }
});

test("ordinary apps are not mis-categorized", () => {
  assert.equal(getDeniedCategoryForApp(NPP.bundleId, NPP.displayName), null);
  assert.equal(getDeniedCategoryForApp(NOTEPAD.bundleId, NOTEPAD.displayName), null);
});

// ─── Coordinate frame ────────────────────────────────────────────────────
// Regression for the "1.843 / 1.227" drift: a long-session model starts
// multiplying image pixels by a physical-pixel or logical-point ratio, and
// the server scales a second time. See coordinateFrame.ts.

const shot = {
  base64: "",
  width: 1389,
  height: 868,
  displayWidth: 2560,
  displayHeight: 1600,
  originX: 0,
  originY: 0,
};
const display = {
  width: 2560,
  height: 1600,
  scaleFactor: 1.5,
  originX: 100,
  originY: 0,
};
const pixelsFrame = { mode: "pixels", screenshot: shot };

test("the reminder restates the rule without any number the model could multiply by", () => {
  const reminder = coordinateReminder("pixels");
  assert.match(reminder, /^\[COORD FRAME\]/);
  assert.match(reminder, /Never apply any conversion/);
  assert.doesNotMatch(reminder, /Grid labels/, "opt-in overlay is not promised by default");
  assert.doesNotMatch(reminder, /\d/, "no ratio / dimension figures in pixels-mode reminder");
  assert.match(coordinateReminder("normalized_0_100"), /percentages/);
  assert.match(COORD_MONITOR_DISCLAIMER, /never use them for coordinate math/);
});

test("verbatim image pixels pass the frame gate", () => {
  assert.equal(
    validateModelCoordinateFrame("left_click", { coordinate: [600, 400] }, pixelsFrame),
    undefined,
  );
  assert.equal(
    validateModelCoordinateFrame("wait", { duration: 1 }, pixelsFrame),
    undefined,
  );
  assert.equal(
    validateModelCoordinateFrame("zoom", { region: [0, 0, 5000, 5000] }, pixelsFrame),
    undefined,
    "zoom has its own region check and never changes the frame",
  );
});

test("physical-pixel rescaling (x1.843) is rejected before any click", () => {
  const err = validateModelCoordinateFrame(
    "left_click",
    { coordinate: [1000 * 1.843, 600 * 1.843] },
    pixelsFrame,
  );
  assert.match(err, /\[COORD FRAME\]/);
  assert.match(err, /outside the last screenshot image/);
  assert.match(err, /not a conversion factor/);
});

test("a small ratio that stays inside the image is a documented blind spot", () => {
  // The frame gate is a bound check, not a lie detector. This is exactly why
  // [COORD FRAME] is repeated on every single tool result instead of being
  // stated once in the skill doc.
  assert.equal(
    validateModelCoordinateFrame(
      "left_click",
      { coordinate: [600 * 1.227, 400 * 1.227] },
      pixelsFrame,
    ),
    undefined,
  );
});

test("drag start coordinate is checked too", () => {
  assert.match(
    validateModelCoordinateFrame(
      "left_click_drag",
      { coordinate: [700, 500], start_coordinate: [10, 900] },
      pixelsFrame,
    ),
    /outside the last screenshot image/,
  );
});

test("no screenshot anchor is a hard error, not a /scaleFactor guess", () => {
  const err = validateModelCoordinateFrame(
    "mouse_move",
    { coordinate: [600, 400] },
    { mode: "pixels" },
  );
  assert.match(err, /No screenshot anchor/);
  assert.equal(
    validateModelCoordinateFrame(
      "mouse_move",
      { coordinate: [50, 50] },
      { mode: "normalized_0_100" },
    ),
    undefined,
    "percentages need live display geometry, not a screenshot",
  );
  assert.match(
    validateModelCoordinateFrame(
      "scroll",
      { coordinate: [120, 50] },
      { mode: "normalized_0_100" },
    ),
    /outside 0-100/,
  );
});

test("scaleCoord uses capture-time image dims and ignores scaleFactor entirely", () => {
  const a = _test.scaleCoord(600, 400, "pixels", display, shot, {});
  const b = _test.scaleCoord(
    600,
    400,
    "pixels",
    { ...display, scaleFactor: 2.5 },
    shot,
    {},
  );
  assert.deepEqual(a, b);
  // The ratio comes from the capture-time screenshot snapshot; the ORIGIN
  // comes from the coordinate frame (display) — the same frame normalized
  // mode already used. In real foreground calls displayForCoordFrame hands
  // scaleCoord the same display the screenshot came from, so frame origin ==
  // shot origin and the click stays coherent with the captured display.
  assert.deepEqual(a, {
    x: Math.round((600 * shot.displayWidth) / shot.width) + display.originX,
    y: Math.round((400 * shot.displayHeight) / shot.height) + display.originY,
  });
  assert.throws(
    () => _test.scaleCoord(600, 400, "pixels", display, undefined, {}),
    /No screenshot anchor/,
  );
});

// Real bug from a right-upper (Display 3) monitor: zoom cropped the primary
// screen because the region was folded to physical pixels without adding the
// display origin. Primary origin (0,0) hid it.
test("zoom region on a non-primary display includes the capture-time origin", () => {
  const offscreen = { ...shot, originX: 1920, originY: -1080 };
  const region = [100, 50, 300, 250];
  const primary = _test.zoomRegionToPhysical(region, shot);
  const off = _test.zoomRegionToPhysical(region, offscreen);

  // Same downsample ratio, same crop size — only the absolute position moves.
  assert.equal(off.x, primary.x + offscreen.originX);
  assert.equal(off.y, primary.y + offscreen.originY);
  assert.equal(off.w, primary.w);
  assert.equal(off.h, primary.h);
  assert.notEqual(off.x, primary.x);
  assert.notEqual(off.y, primary.y);
});

// The click path is the reference implementation for the same transform. Pin
// its non-primary behaviour too, so a future "simplification" cannot bring
// back drift on secondary monitors. Self-consistent scenario: the frame is
// the same non-primary display the screenshot came from (what
// displayForCoordFrame actually hands over in foreground mode).
test("pixels clicks on a non-primary display use the frame origin", () => {
  const offscreen = { ...shot, originX: 1920, originY: -1080 };
  const offscreenDisplay = { ...display, originX: 1920, originY: -1080 };
  assert.deepEqual(
    _test.scaleCoord(600, 400, "pixels", offscreenDisplay, offscreen, {}),
    {
      x: Math.round((600 * offscreen.displayWidth) / offscreen.width) + 1920,
      y: Math.round((400 * offscreen.displayHeight) / offscreen.height) - 1080,
    },
  );
});

test("type encoding precedence: per-call > env > auto", () => {
  const key = "COMPUTER_USE_TEXT_ENCODING";
  const saved = process.env[key];
  try {
    delete process.env[key];
    assert.equal(_test.resolveTextEncoding(undefined), "auto");
    process.env[key] = "mbcs";
    assert.equal(
      _test.resolveTextEncoding(undefined),
      "mbcs",
      "env must apply when the tool argument is omitted",
    );
    assert.equal(
      _test.resolveTextEncoding("utf16"),
      "utf16",
      "the per-call argument must win over env",
    );
    process.env[key] = "not-a-mode";
    assert.equal(_test.resolveTextEncoding(undefined), "auto");
  } finally {
    if (saved === undefined) delete process.env[key];
    else process.env[key] = saved;
  }
});

test("type tool exposes the encoding override for ANSI-core wrappers", () => {
  const caps = {
    screenshotFiltering: "none",
    platform: "windows",
    supportsMultiDisplay: true,
  };
  const tools = buildComputerUseTools(caps, "pixels", undefined, true);
  const typeTool = tools.find((t) => t.name === "type");
  assert.ok(typeTool, "type tool exists");
  const enc = typeTool.inputSchema.properties.encoding;
  assert.ok(enc, "encoding param exists");
  assert.deepEqual(enc.enum, ["auto", "utf16", "mbcs"]);
  assert.match(enc.description, /Background mode only/);
  assert.match(enc.description, /per control/);
});

test("image budget produces the frame dimensions the gate validates against", () => {
  assert.deepEqual(targetImageSize(2560, 1600, API_RESIZE_PARAMS), [1389, 868]);
});

test("coordinate grid is off by default and opt-in via env=1", () => {
  const saved = process.env.COMPUTER_USE_COORD_GRID;
  try {
    delete process.env.COMPUTER_USE_COORD_GRID;
    assert.equal(getCoordinateGridEnabled(), false);
    process.env.COMPUTER_USE_COORD_GRID = "0";
    assert.equal(getCoordinateGridEnabled(), false);
    process.env.COMPUTER_USE_COORD_GRID = "1";
    assert.equal(
      getCoordinateGridEnabled(),
      getChicagoCoordinateMode() === "pixels",
      "never draw pixel labels in normalized_0_100 mode",
    );
  } finally {
    if (saved === undefined) delete process.env.COMPUTER_USE_COORD_GRID;
    else process.env.COMPUTER_USE_COORD_GRID = saved;
  }
});

// ─── Transport-agnostic runtime ──────────────────────────────────────────
// A host that does not speak MCP calls `runtime.invoke()` directly. Two ways
// that goes silently wrong: the screenshot blob (tens of megabytes of base64)
// reaches the host's log or context, or the [COORD FRAME] note is forgotten and
// a long session starts rescaling coordinates.

const rawWithBlob = {
  content: [{ type: "text", text: '{"ok":true}' }],
  isError: false,
  screenshot: { ...shot, base64: "A".repeat(1024) },
  telemetry: { error_kind: "bad_args" },
};

test("runtime.invoke strips the screenshot blob but keeps the payload and telemetry", () => {
  const reply = finalizeToolResult(rawWithBlob, "pixels");
  assert.equal(reply.content[0].text, '{"ok":true}', "content[0] must stay untouched");
  assert.equal("screenshot" in reply, false, "the base64 blob must not reach a non-MCP host");
  assert.equal(reply.telemetry?.error_kind, "bad_args");
});

test("runtime.invoke appends the same note the MCP transport appends", () => {
  // Two implementations exist by necessity (the vendor layer cannot import its
  // host). This pins them to one string so a future edit cannot make the
  // non-MCP entry point drift into a different coordinate story.
  for (const mode of ["pixels", "normalized_0_100"]) {
    const reply = finalizeToolResult(rawWithBlob, mode);
    assert.equal(reply.content.at(-1).type, "text");
    assert.equal(reply.content.at(-1).text, coordinateReminder(mode));
  }
});

test("venv bootstrap failure names the causes instead of an opaque exit code", () => {
  // Real-world 0.9.0 acceptance run: on a pyenv-win machine `python` resolves
  // (PATH search) to the Microsoft Store alias stub, which exits 9009 with
  // empty output, and the old message "code 9009: unknown error" gave nothing.
  const message = venvCreationFailure({ code: 1, stderr: "" }, { code: 9009, stderr: "" });
  assert.match(message, /py -3: exit 1/);
  assert.match(message, /python: exit 9009 \(no output\)/);
  assert.match(message, /Microsoft Store alias stub/);
  assert.match(message, /pyenv-win shim/);
  assert.match(message, /python\.org|py launcher/);
  assert.match(message, /-m venv ".+venv"/, "manual bootstrap needs the actual venv path");
});

test("background mode switches the coordinate story and the gate text", () => {
  // The [COORD FRAME] note must tell the truth per mode: in background mode
  // the frame is the target window's client area, never a full-screen shot.
  assert.match(coordinateReminder("pixels", true), /target window/);
  assert.doesNotMatch(coordinateReminder("pixels", true), /full-screen/);
  assert.match(coordinateReminder("normalized_0_100", true), /target window's client area/);
  // Foreground wording must be unchanged — the two modes must never bleed.
  assert.doesNotMatch(coordinateReminder("pixels", false), /target window/);
  assert.match(coordinateReminder("pixels", false), /full-screen screenshot/);

  const caps = { screenshotFiltering: "none", platform: "win32" };
  const bgTools = buildComputerUseTools(caps, "pixels", undefined, true);
  assert.equal(bgTools.length, 27, "background mode must not change the tool set");
  assert.ok(bgTools.some((tool) => tool.name === "set_background_mode"));
  assert.ok(bgTools.some((tool) => tool.name === "list_windows"));
  const byName = Object.fromEntries(bgTools.map((tool) => [tool.name, tool]));
  assert.match(byName.screenshot.description, /target window/);
  assert.match(byName.open_application.description, /Select the target window/);
  const windowTitleParam = byName.open_application.inputSchema.properties.window_title;
  assert.ok(windowTitleParam, "open_application exposes window_title");
  assert.match(windowTitleParam.description, /substring/);
  assert.ok(
    byName.left_click.inputSchema.properties.via_uia,
    "left_click exposes the explicit UI Automation channel",
  );
  assert.deepEqual(
    byName.left_click.inputSchema.properties.uia_action.enum,
    ["default", "invoke", "select", "expand", "collapse", "toggle"],
  );
  assert.ok(
    byName.type.inputSchema.properties.via_uia &&
      byName.type.inputSchema.properties.coordinate &&
      byName.type.inputSchema.properties.append,
    "type exposes via_uia + coordinate + append",
  );
  assert.ok(byName.list_windows, "list_windows is registered");
  assert.match(byName.left_click.description, /target window must be selected/);
  assert.doesNotMatch(byName.left_click.description, /frontmost application/);
  assert.match(byName.switch_display.description, /Not available in background mode/);

  const fgTools = buildComputerUseTools(caps, "pixels", undefined, false);
  const fg = Object.fromEntries(fgTools.map((tool) => [tool.name, tool]));
  assert.match(fg.left_click.description, /frontmost application/);
  assert.match(fg.screenshot.description, /primary display/);
});

// ---------------------------------------------------------------------------
// Background-mode coordinate frame regressions.
//
// Real bug, found against an xcgui demo (DPI-virtualized window, 150% display,
// window NOT at (0,0)): windowFrameFromShot kept the shot's clientOrigin, so
// background scaleCoord produced SCREEN coordinates that the helper consumed
// as CLIENT coordinates — and offset a second time. Every posted click landed
// outside the window; zoom regions cropped the wrong area too. A window at
// (0,0) hides the whole class of bug because origin (0,0) is additive-neutral.
// ---------------------------------------------------------------------------

const demoShot = {
  base64: "",
  width: 1289,
  height: 924,
  displayWidth: 1800, // client size in physical px (150% display)
  displayHeight: 1290,
  originX: 381, // client origin on screen
  originY: 120,
};

test("background frame origin stays (0,0) — scaleCoord output is a CLIENT coordinate", () => {
  const frame = _test.windowFrameFromShot(demoShot);
  assert.deepEqual(frame, {
    width: 1800,
    height: 1290,
    scaleFactor: 1,
    originX: 0,
    originY: 0,
  });

  // End-to-end with the demo's real numbers: image-px (181,72) is the second
  // tab; it must map to client-px (253,101) — with the old frame this came
  // out as (634,221), i.e. the tab click landed in empty card space.
  const { x, y } = _test.scaleCoord(181, 72, "pixels", frame, demoShot, {});
  assert.deepEqual({ x, y }, { x: 253, y: 101 });
});

test("zoomRegionToClient subtracts the client origin; foreground variant keeps it", () => {
  const region = [720, 250, 1240, 560];
  const physical = _test.zoomRegionToPhysical(region, demoShot);
  const client = _test.zoomRegionToClient(region, demoShot);
  assert.equal(client.x, physical.x - demoShot.originX);
  assert.equal(client.y, physical.y - demoShot.originY);
  assert.equal(client.w, physical.w);
  assert.equal(client.h, physical.h);
  // Foreground behaviour is unchanged: screen-space output, origin folded in.
  assert.equal(physical.x, (720 * demoShot.displayWidth) / demoShot.width + demoShot.originX);
});

test("app resolution accepts the exe name and path, not just the FileDescription", () => {
  // Real case: demo.exe's FileDescription is "xui demo"; the model passed
  // "demo.exe" or the full path and request_access answered not_installed.
  const grant = { bundleId: "c:\\tools\\demo.exe", displayName: "xui demo" };
  for (const name of ["xui demo", "demo", "demo.exe", "D:\\Tools\\Demo.EXE"]) {
    const result = resolveGrantedApp(name, [grant]);
    assert.equal(result.kind, "ok", `${name} should resolve`);
    assert.equal(result.grant.bundleId, grant.bundleId);
  }
  assert.equal(resolveGrantedApp("nope.exe", [grant]).kind, "none");

  const installed = [
    { bundleId: grant.bundleId, displayName: grant.displayName, path: grant.bundleId },
  ];
  for (const name of ["xui demo", "demo", "demo.exe", "D:\\Tools\\Demo.EXE"]) {
    const resolved = _test.resolveRequestedApps([name], installed, new Set())[0];
    assert.equal(resolved.resolved?.bundleId, grant.bundleId, `${name} should resolve`);
  }
  assert.equal(
    _test.resolveRequestedApps(["nope.exe"], installed, new Set())[0].resolved,
    undefined,
  );
});

test("execFileNoThrow reports a timeout instead of hanging", async () => {
  // A hung target app must not leave the helper (and the MCP call) waiting
  // forever; the bridge now kills it and surfaces "timed out" explicitly.
  const started = Date.now();
  const result = await execFileNoThrow(
    process.execPath,
    ["-e", "setTimeout(() => {}, 5000)"],
    { timeoutMs: 300 },
  );
  assert.equal(result.timedOut, true);
  assert.notEqual(result.code, 0);
  assert.ok(Date.now() - started < 4000, "the child must be killed, not awaited");
});
