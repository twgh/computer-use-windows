/**
 * MCP tool schemas for the computer-use server. Modeled on a plain
 * `Tool`-shaped browser-tools MCP layout (plain object literals, no zod).
 *
 * Coordinate descriptions are baked in at tool-list build time from the
 * `chicago_coordinate_mode` gate. The model sees exactly ONE coordinate
 * convention in the param descriptions and never learns the other exists.
 * The host (`serverDef.ts`) reads the same frozen gate value for
 * `scaleCoord` — both must agree or clicks land in the wrong space.
 */

import type { Tool } from "@modelcontextprotocol/sdk/types.js";

import { COORD_MONITOR_DISCLAIMER } from "./coordinateFrame.js";
import type { CoordinateMode } from "./types.js";

// See packages/desktop/computer-use-mcp/COORDINATES.md before touching any
// model-facing coordinate text. Chrome's browserTools.ts:143 is the reference
// phrasing — "pixels from the left edge", no geometry, no number to do math
// with. The prohibition is explicit (not just "the server handles scaling"):
// in long sessions models re-derive a DPI / resize ratio and multiply image
// pixels by it, which double-scales every click.
const NO_CONVERSION_SUFFIX =
  " Do NOT rescale: never multiply or divide by DPI, display resolution, or " +
  "an image-resize ratio — the server maps image pixels to the screen.";
// The batch item schema is built outside the coordinateMode closure, so its
// wording has to hold for BOTH conventions.
const BATCH_COORD_SUFFIX =
  " Same coordinate convention as the standalone actions: send the value " +
  "verbatim, with no DPI / resolution / resize math.";
const COORD_DESC: Record<CoordinateMode, { x: string; y: string }> = {
  pixels: {
    x:
      "Horizontal pixel position copied verbatim from the most recent full-screen screenshot image, measured from its left edge." +
      NO_CONVERSION_SUFFIX,
    y:
      "Vertical pixel position copied verbatim from the most recent full-screen screenshot image, measured from its top edge." +
      NO_CONVERSION_SUFFIX,
  },
  normalized_0_100: {
    x: "Horizontal position as a percentage of screen width, 0.0–100.0 (0 = left edge, 100 = right edge). Send it verbatim; never convert it to or from pixel values.",
    y: "Vertical position as a percentage of screen height, 0.0–100.0 (0 = top edge, 100 = bottom edge). Send it verbatim; never convert it to or from pixel values.",
  },
};

// Background-window mode variants: the coordinate frame is the target
// window's client area, not a monitor.
const COORD_DESC_BACKGROUND: Record<CoordinateMode, { x: string; y: string }> = {
  pixels: {
    x:
      "Horizontal pixel position copied verbatim from the most recent screenshot of the target window, measured from its left edge." +
      NO_CONVERSION_SUFFIX,
    y:
      "Vertical pixel position copied verbatim from the most recent screenshot of the target window, measured from its top edge." +
      NO_CONVERSION_SUFFIX,
  },
  normalized_0_100: {
    x: "Horizontal position as a percentage of the target window's client-area width, 0.0–100.0 (0 = left edge, 100 = right edge). Send it verbatim; never convert it to or from pixel values.",
    y: "Vertical position as a percentage of the target window's client-area height, 0.0–100.0 (0 = top edge, 100 = bottom edge). Send it verbatim; never convert it to or from pixel values.",
  },
};

const FRONTMOST_GATE_DESC =
  "The frontmost application must be in the session allowlist at the time of this call, or this tool returns an error and does nothing.";

// Background mode: there is no "frontmost" — the gate is the bound window's grant.
const TARGET_GATE_DESC =
  "A target window must be selected (open_application) and its app must be in the session allowlist at the time of this call, or this tool returns an error and does nothing. Input is posted to that window; the user's mouse, keyboard and focus are not touched.";

/**
 * Item schema for the `actions` array in `computer_batch`, `teach_step`, and
 * `teach_batch`. All three dispatch through the same `dispatchAction` path
 * with the same validation — keep this enum in sync with `BATCHABLE_ACTIONS`
 * in toolCalls.ts.
 */
const BATCH_ACTION_ITEM_SCHEMA = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: [
        "key",
        "type",
        "mouse_move",
        "left_click",
        "left_click_drag",
        "right_click",
        "middle_click",
        "double_click",
        "triple_click",
        "scroll",
        "hold_key",
        "screenshot",
        "cursor_position",
        "left_mouse_down",
        "left_mouse_up",
        "wait",
      ],
      description: "The action to perform.",
    },
    coordinate: {
      type: "array",
      items: { type: "number" },
      minItems: 2,
      maxItems: 2,
      description:
        "(x, y) for click/mouse_move/scroll/left_click_drag end point." +
        BATCH_COORD_SUFFIX,
    },
    start_coordinate: {
      type: "array",
      items: { type: "number" },
      minItems: 2,
      maxItems: 2,
      description:
        "(x, y) drag start — left_click_drag only. Omit to drag from current cursor." +
        BATCH_COORD_SUFFIX,
    },
    text: {
      type: "string",
      description:
        "For type: the text. For key/hold_key: the chord string. For click/scroll: modifier keys to hold.",
    },
    scroll_direction: {
      type: "string",
      enum: ["up", "down", "left", "right"],
    },
    scroll_amount: { type: "integer", minimum: 0, maximum: 100 },
    duration: {
      type: "number",
      description: "Seconds (0–100). For hold_key/wait.",
    },
    repeat: {
      type: "integer",
      minimum: 1,
      maximum: 100,
      description: "For key: repeat count.",
    },
  },
  required: ["action"],
};

/**
 * Build the tool list. Parameterized by capabilities and coordinate mode so
 * descriptions are honest and unambiguous (plan §1 — "Unfiltered + honest").
 *
 * `coordinateMode` MUST match what the host passes to `scaleCoord` at tool-
 * -call time. Both should read the same frozen-at-load gate constant.
 *
 * `installedAppNames` — optional pre-sanitized list of app display names to
 * enumerate in the `request_access` description. The caller is responsible
 * for sanitization (length cap, character allowlist, sort, count cap) —
 * this function just splices the list into the description verbatim. Omit
 * to fall back to the generic "display names or bundle IDs" wording.
 */
export function buildComputerUseTools(
  caps: {
    screenshotFiltering: "native" | "none";
    platform: "win32" | "win32";
    /** Include request_teach_access + teach_step. Read once at server construction. */
    teachMode?: boolean;
  },
  coordinateMode: CoordinateMode,
  installedAppNames?: string[],
  backgroundWindow = false,
): Tool[] {
  const coord = backgroundWindow ? COORD_DESC_BACKGROUND[coordinateMode] : COORD_DESC[coordinateMode];
  const inputGateDesc = backgroundWindow ? TARGET_GATE_DESC : FRONTMOST_GATE_DESC;

  // Shared hint suffix for BOTH request_access and request_teach_access —
  // they use the same resolveRequestedApps path, so the model should get
  // the same enumeration for both.
  const installedAppsHint =
    installedAppNames && installedAppNames.length > 0
      ? ` Available applications on this machine: ${installedAppNames.join(", ")}.`
      : "";

  // [x, y]` tuple — param shape for all
  // click/move/scroll tools.
  const coordinateTuple = {
    type: "array",
    items: { type: "number" },
    minItems: 2,
    maxItems: 2,
    description: `(x, y): ${coord.x}`,
  };
  // Modifier hold during click. Shared across all 5 click variants.
  const clickModifierText = {
    type: "string",
    description:
      'Modifier keys to hold during the click (e.g. "shift", "ctrl+shift"). Supports the same syntax as the key tool.',
  };

  const screenshotDesc = backgroundWindow
    ? "Capture the client area of the selected target window (background mode). The user's screen, mouse and keyboard are not touched. Select a window with open_application first."
    : caps.screenshotFiltering === "native"
      ? "Take a screenshot of the primary display. Applications not in the session allowlist are excluded at the compositor level — only granted apps and the desktop are visible."
      : "Take a screenshot of the primary display. On this platform, screenshots are NOT filtered — all open windows are visible. Input actions targeting apps not in the session allowlist are rejected.";

  const screenshotCoordNote = backgroundWindow
    ? " The returned window image is what subsequent click coordinates are relative to. " +
      "Every tool result restates this in a [COORD FRAME] note." +
      NO_CONVERSION_SUFFIX
    : coordinateMode === "normalized_0_100"
      ? " Coordinates are percentages of the target display, sent verbatim; " +
        "see the [COORD FRAME] note on every result."
      : " The returned image is what subsequent click coordinates are relative to. " +
        "Every tool result restates this in a [COORD FRAME] note." +
        NO_CONVERSION_SUFFIX;

  return [
    {
      name: "request_access",
      description:
        "Request user permission to control a set of applications for this session. Must be called before any other tool in this server. " +
        "The user sees a single dialog listing all requested apps and either allows the whole set or denies it. " +
        "Call this again mid-session to add more apps; previously granted apps remain granted. " +
        "Returns the granted apps, denied apps, and screenshot filtering capability.",
      inputSchema: {
        type: "object" as const,
        properties: {
          apps: {
            type: "array",
            items: { type: "string" },
            description:
              "Application display names (e.g. \"Slack\", \"Calendar\") or bundle identifiers (e.g. \"com.tinyspeck.slackmacgap\"). Display names are resolved case-insensitively against installed apps. On Windows the exe name (`demo.exe`) and the full exe path (`D:\\tools\\demo.exe`) also resolve, even when the display name is a different FileDescription (e.g. `xui demo`)." +
              installedAppsHint,
          },
          reason: {
            type: "string",
            description:
              "One-sentence explanation shown to the user in the approval dialog. Explain the task, not the mechanism.",
          },
          clipboardRead: {
            type: "boolean",
            description:
              "Also request permission to read the user's clipboard (separate checkbox in the dialog).",
          },
          clipboardWrite: {
            type: "boolean",
            description:
              "Also request permission to write the user's clipboard. When granted, multi-line `type` calls use the clipboard fast path.",
          },
          systemKeyCombos: {
            type: "boolean",
            description:
              "Also request permission to send system-level key combos (quit app, switch app, lock screen). Without this, those specific combos are blocked.",
          },
        },
        required: ["apps", "reason"],
      },
    },

    {
      name: "screenshot",
      description:
        screenshotDesc +
        " Returns an error if the allowlist is empty." +
        screenshotCoordNote,
      inputSchema: {
        type: "object" as const,
        properties: {
          save_to_disk: {
            type: "boolean",
            description:
              "Save the image to disk so it can be attached to a message for the user. Returns the saved path in the tool result. Only set this when you intend to share the image — screenshots you're just looking at don't need saving.",
          },
        },
        required: [],
      },
    },

    {
      name: "zoom",
      description: backgroundWindow
        ? "Take a higher-resolution screenshot of a specific region of the last screenshot of the target window. Use this liberally to inspect small text, button labels, or fine UI details. " +
          "IMPORTANT: Coordinates in subsequent click calls always refer to the full target-window screenshot, never the zoomed image. This tool is read-only for inspecting detail."
        : "Take a higher-resolution screenshot of a specific region of the last full-screen screenshot. Use this liberally to inspect small text, button labels, or fine UI details that are hard to read in the downsampled full-screen image. " +
          "IMPORTANT: Coordinates in subsequent click calls always refer to the full-screen screenshot, never the zoomed image. This tool is read-only for inspecting detail.",
      inputSchema: {
        type: "object" as const,
        properties: {
          region: {
            type: "array",
            items: { type: "integer" },
            minItems: 4,
            maxItems: 4,
            description: backgroundWindow
              ? "(x0, y0, x1, y1): Rectangle to zoom into, in the coordinate space of the most recent screenshot of the target window. x0,y0 = top-left, x1,y1 = bottom-right."
              : "(x0, y0, x1, y1): Rectangle to zoom into, in the coordinate space of the most recent full-screen screenshot. x0,y0 = top-left, x1,y1 = bottom-right.",
          },
          save_to_disk: {
            type: "boolean",
            description:
              "Save the image to disk so it can be attached to a message for the user. Returns the saved path in the tool result. Only set this when you intend to share the image.",
          },
        },
        required: ["region"],
      },
    },

    {
      name: "left_click",
      description:
        `Left-click at the given coordinates. ${inputGateDesc}` +
        (backgroundWindow
          ? " Set `via_uia: true` for WPF/XAML controls that ignore posted messages: the control's default action is invoked through UI Automation (requires the optional `comtypes` package in the runtime venv)."
          : ""),
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
          text: clickModifierText,
          via_uia: {
            type: "boolean",
            description:
              "Background mode only: invoke the control through UI Automation instead of posting a mouse message. Use for WPF/XAML apps that ignore posted input. Requires `comtypes` in the runtime venv; only left single clicks map to a default action.",
          },
          uia_action: {
            type: "string",
            enum: ["default", "invoke", "select", "expand", "collapse", "toggle"],
            description:
              "With via_uia: which UI Automation pattern to use. default = Invoke → Select → Toggle → DoDefaultAction; expand/collapse drive combo boxes and tree nodes, select drives list/table rows.",
          },
        },
        required: ["coordinate"],
      },
    },

    {
      name: "double_click",
      description: `Double-click at the given coordinates. Selects a word in most text editors. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
          text: clickModifierText,
        },
        required: ["coordinate"],
      },
    },

    {
      name: "triple_click",
      description: `Triple-click at the given coordinates. Selects a line in most text editors. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
          text: clickModifierText,
        },
        required: ["coordinate"],
      },
    },

    {
      name: "right_click",
      description: `Right-click at the given coordinates. Opens a context menu in most applications. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
          text: clickModifierText,
        },
        required: ["coordinate"],
      },
    },

    {
      name: "middle_click",
      description: `Middle-click (scroll-wheel click) at the given coordinates. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
          text: clickModifierText,
        },
        required: ["coordinate"],
      },
    },

    {
      name: "type",
      description:
        `Type text into whatever currently has keyboard focus. ${inputGateDesc} Newlines are supported. For keyboard shortcuts use \`key\` instead.` +
        (backgroundWindow
          ? " For WPF/XAML inputs that ignore WM_CHAR, pass `via_uia: true` plus the control's `coordinate`: UI Automation then REPLACES that control's value (no caret, not typing)."
          : ""),
      inputSchema: {
        type: "object" as const,
        properties: {
          text: { type: "string", description: "Text to type." },
          encoding: {
            type: "string",
            enum: ["auto", "utf16", "mbcs"],
            description:
              'Background mode only: how WM_CHAR carries the text. "auto" (default) probes the window class; "utf16" posts UTF-16 code units; "mbcs" posts ANSI-codepage bytes. Self-drawn frameworks (e.g. XCGUI) may differ per control — the same app can have one edit that consumes UTF-16 units and another that reinterprets them as DBCS bytes (CJK turns to garbage); probe with ASCII first, then pick per target control. Foreground input ignores this.',
          },
          via_uia: {
            type: "boolean",
            description:
              "Background mode only: set the control's value through UI Automation instead of posting WM_CHAR. Requires `coordinate` and the optional `comtypes` package. This REPLACES the field's previous value (ValuePattern has no caret).",
          },
          coordinate: {
            type: "array",
            items: { type: "number" },
            minItems: 2,
            maxItems: 2,
            description:
              "With via_uia: [x, y] of the target control, read off the last window screenshot. Optional when a previous mouse_move/click on the control already set the background pointer position.",
          },
          append: {
            type: "boolean",
            description:
              "With via_uia: append to the control's current value instead of replacing it (reads CurrentValue, then SetValue(current + text)). Still no caret semantics.",
          },
        },
        required: ["text"],
      },
    },

    {
      name: "key",
      description:
        `Press a key or key combination (e.g. "return", "escape", "cmd+a", "ctrl+shift+tab"). ${inputGateDesc} ` +
        "System-level combos (quit app, switch app, lock screen) require the `systemKeyCombos` grant — without it they return an error. All other combos work.",
      inputSchema: {
        type: "object" as const,
        properties: {
          text: {
            type: "string",
            description: 'Modifiers joined with "+", e.g. "cmd+shift+a".',
          },
          repeat: {
            type: "integer",
            minimum: 1,
            maximum: 100,
            description: "Number of times to repeat the key press. Default is 1.",
          },
        },
        required: ["text"],
      },
    },

    {
      name: "scroll",
      description: `Scroll at the given coordinates. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
          scroll_direction: {
            type: "string",
            enum: ["up", "down", "left", "right"],
            description: "Direction to scroll.",
          },
          scroll_amount: {
            type: "integer",
            minimum: 0,
            maximum: 100,
            description: "Number of scroll ticks.",
          },
        },
        required: ["coordinate", "scroll_direction", "scroll_amount"],
      },
    },

    {
      name: "left_click_drag",
      description: `Press, move to target, and release. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: {
            ...coordinateTuple,
            description: `(x, y) end point: ${coord.x}`,
          },
          start_coordinate: {
            ...coordinateTuple,
            description: `(x, y) start point. If omitted, drags from the current cursor position. ${coord.x}`,
          },
        },
        required: ["coordinate"],
      },
    },

    {
      name: "mouse_move",
      description: backgroundWindow
        ? `Move the posted pointer inside the target window without clicking, useful for triggering hover states. ${inputGateDesc} It does not move the user's real cursor; left_mouse_down / left_mouse_up post at this position.`
        : `Move the mouse cursor without clicking. Useful for triggering hover states. ${inputGateDesc}`,
      inputSchema: {
        type: "object" as const,
        properties: {
          coordinate: coordinateTuple,
        },
        required: ["coordinate"],
      },
    },

    {
      name: "open_application",
      description: backgroundWindow
        ? "Select the target window of an already-granted application for background mode. Nothing is launched and no focus changes — subsequent screenshots capture this window and input is posted to it. Re-call it to switch targets; use `window_title` when the app has several windows."
        : "Bring an application to the front, launching it if necessary. The target application must already be in the session allowlist — call request_access first.",
      inputSchema: {
        type: "object" as const,
        properties: {
          app: {
            type: "string",
            description:
              "Display name (e.g. \"Slack\"), bundle identifier (e.g. \"com.tinyspeck.slackmacgap\"), or on Windows the exe name / full exe path (`demo.exe`, `D:\\tools\\demo.exe`). The latter two also match when the display name is a different FileDescription (`xui demo`).",
          },
          window_title: {
            type: "string",
            description:
              "Background mode only: case-insensitive substring of the target window's title, for apps with several windows (two notepads, several Explorer windows). The topmost matching window is selected; omit to take the topmost window of the app. Ignored in foreground mode.",
          },
        },
        required: ["app"],
      },
    },

    {
      name: "list_windows",
      description:
        "List the visible windows (including minimized ones) of granted applications. Read-only: no input, no screenshots. Use it to discover the exact title to pass as open_application.window_title when an app has several windows.",
      inputSchema: {
        type: "object" as const,
        properties: {
          app: {
            type: "string",
            description:
              "Optional display name or bundle id. Omit to list every granted app's windows.",
          },
        },
        required: [],
      },
    },

    {
      name: "switch_display",
      description: backgroundWindow
        ? "Not available in background mode: screenshots follow the selected target window across monitors automatically. Use open_application to select a different app's window instead."
        : "Switch which monitor subsequent screenshots capture. Use this when the " +
        "application you need is on a different monitor than the one shown. " +
        "The screenshot tool tells you which monitor it captured and lists " +
        "other attached monitors by name — pass one of those names here. " +
        "After switching, call screenshot to see the new monitor. " +
        'Pass "auto" to return to automatic monitor selection.',
      inputSchema: {
        type: "object" as const,
        properties: {
          display: {
            type: "string",
            description:
              'Monitor name from the screenshot note (e.g. "Built-in Retina Display", ' +
              '"LG UltraFine"), or "auto" to re-enable automatic selection. ' +
              COORD_MONITOR_DISCLAIMER,
          },
        },
        required: ["display"],
      },
    },

    {
      name: "list_granted_applications",
      description:
        "List the applications currently in the session allowlist, plus the active grant flags and coordinate mode. No side effects.",
      inputSchema: {
        type: "object" as const,
        properties: {},
        required: [],
      },
    },

    {
      name: "set_background_mode",
      description:
        "Switch how input and screenshots are delivered; takes effect on the NEXT call, no server restart needed. " +
        'background=true: input is posted to the target window selected via open_application and screenshots capture that window\'s client area — the user keeps the real mouse, keyboard and focus. ' +
        "background=false (default): input uses the real cursor and keyboard, screenshots capture the display, open_application brings apps to the front. " +
        "Requires request_access grants either way. In background mode the first actions must be open_application (select the window) then screenshot. " +
        "COMPUTER_USE_BACKGROUND in the MCP config only sets the startup default. Call tools/list again after switching to see the updated tool descriptions — behaviour has already switched.",
      inputSchema: {
        type: "object" as const,
        properties: {
          background: {
            type: "boolean",
            description: "true → background (post to the target window); false → foreground (real cursor and display capture).",
          },
        },
        required: ["background"],
      },
    },

    {
      name: "release_lock",
      description: backgroundWindow
        ? "Release this session's lock on the target window. Only one agent session can drive the target window at a time (the user's own mouse and keyboard are never locked); " +
          "call this when your computer-use task is finished so a concurrently running session can take over."
        : "Release this session's lock on the desktop. Only one agent session can drive the mouse/keyboard/screens at a time; " +
        "call this when your computer-use task is finished (or paused for an extended period) so a concurrently running session " +
        "can take over. If you need the desktop again later, just call an action tool — the lock is re-acquired automatically " +
        "when it is free.",
      inputSchema: {
        type: "object" as const,
        properties: {},
        required: [],
      },
    },

    {
      name: "read_clipboard",
      description:
        "Read the current clipboard contents as text. Requires the `clipboardRead` grant.",
      inputSchema: {
        type: "object" as const,
        properties: {},
        required: [],
      },
    },

    {
      name: "write_clipboard",
      description:
        "Write text to the clipboard. Requires the `clipboardWrite` grant.",
      inputSchema: {
        type: "object" as const,
        properties: {
          text: { type: "string" },
        },
        required: ["text"],
      },
    },

    {
      name: "wait",
      description: "Wait for a specified duration.",
      inputSchema: {
        type: "object" as const,
        properties: {
          duration: {
            type: "number",
            description: "Duration in seconds (0–100).",
          },
        },
        required: ["duration"],
      },
    },

    {
      name: "cursor_position",
      description: backgroundWindow
        ? "Get the real (user's) cursor position in logical points. Background mode never moves that cursor, so this is informational only — do not aim target-window clicks with it; coordinates come from the window screenshot."
        : "Get the current mouse cursor position. Returns image-pixel coordinates relative to the most recent screenshot, or logical points if no screenshot has been taken.",
      inputSchema: {
        type: "object" as const,
        properties: {},
        required: [],
      },
    },

    {
      name: "hold_key",
      description:
        `Press and hold a key or key combination for the specified duration, then release. ${inputGateDesc} ` +
        "System-level combos require the `systemKeyCombos` grant.",
      inputSchema: {
        type: "object" as const,
        properties: {
          text: {
            type: "string",
            description: 'Key or chord to hold, e.g. "space", "shift+down".',
          },
          duration: {
            type: "number",
            description: "Duration in seconds (0–100).",
          },
        },
        required: ["text", "duration"],
      },
    },

    {
      name: "left_mouse_down",
      description: backgroundWindow
        ? `Press the left mouse button in the target window at the last posted pointer position (mouse_move / click), or the client-area centre if none has been posted, and leave it held. ${inputGateDesc} Call left_mouse_up to release.`
        : `Press the left mouse button at the current cursor position and leave it held. ${inputGateDesc} ` +
          "Use mouse_move first to position the cursor. Call left_mouse_up to release. Errors if the button is already held.",
      inputSchema: {
        type: "object" as const,
        properties: {},
        required: [],
      },
    },

    {
      name: "left_mouse_up",
      description: backgroundWindow
        ? `Release the left mouse button in the target window at the last posted pointer position (mouse_move / click), or the client-area centre. ${inputGateDesc} Pairs with left_mouse_down.`
        : `Release the left mouse button at the current cursor position. ${inputGateDesc} ` +
          "Pairs with left_mouse_down. Safe to call even if the button is not currently held.",
      inputSchema: {
        type: "object" as const,
        properties: {},
        required: [],
      },
    },

    {
      name: "computer_batch",
      description:
        "Execute a sequence of actions in ONE tool call. Each individual tool call requires a model→API round trip (seconds); " +
        "batching a predictable sequence eliminates all but one. Use this whenever you can predict the outcome of several actions ahead — " +
        "e.g. click a field, type into it, press Return. Actions execute sequentially and stop on the first error. " +
        (backgroundWindow
          ? `${inputGateDesc} The target-window grant check runs before EACH action inside the batch — if a grant changes mid-batch, the next action's gate fires and the batch stops there. ` +
            "Mid-batch screenshot actions are allowed for inspection but coordinates in subsequent clicks always refer to the PRE-BATCH target-window screenshot. "
          : `${inputGateDesc} The frontmost check runs before EACH action inside the batch — if an action opens a non-allowed app, the next action's gate fires and the batch stops there. ` +
            "Mid-batch screenshot actions are allowed for inspection but coordinates in subsequent clicks always refer to the PRE-BATCH full-screen screenshot. ") +
        "Every coordinate in a batch follows the same rule as a standalone call; see the [COORD FRAME] note on each result." +
        BATCH_COORD_SUFFIX,
      inputSchema: {
        type: "object" as const,
        properties: {
          actions: {
            type: "array",
            minItems: 1,
            items: BATCH_ACTION_ITEM_SCHEMA,
            description:
              'List of actions. Example: [{"action":"left_click","coordinate":[100,200]},{"action":"type","text":"hello"},{"action":"key","text":"Return"}]',
          },
        },
        required: ["actions"],
      },
    },

    ...(caps.teachMode ? buildTeachTools(coord, installedAppsHint) : []),
  ];
}

/**
 * Teach-mode tools. Split out so the spread above stays a single expression;
 * takes `coord` so `teach_step.anchor`'s description uses the same
 * frozen coordinate-mode phrasing as click coords, and `installedAppsHint`
 * so `request_teach_access.apps` gets the same enumeration as
 * `request_access.apps` (same resolution path → same hint).
 */
function buildTeachTools(
  coord: { x: string; y: string },
  installedAppsHint: string,
): Tool[] {
  // Shared between teach_step (top-level) and teach_batch (inside steps[]
  // items). Depends on coord, so it lives inside this factory.
  const teachStepProperties = {
    explanation: {
      type: "string",
      description:
        "Tooltip body text. Explain what the user is looking at and why it matters. " +
        "This is the ONLY place the user sees your words — be complete but concise.",
    },
    next_preview: {
      type: "string",
      description:
        "One line describing exactly what will happen when the user clicks Next. " +
        'Example: "Next: I\'ll click Create Bucket and type the name." ' +
        "Shown below the explanation in a smaller font.",
    },
    anchor: {
      type: "array",
      items: { type: "number" },
      minItems: 2,
      maxItems: 2,
      description:
        `(x, y) — where the tooltip arrow points. ${coord.x} ` +
        "Omit to center the tooltip with no arrow (for general-context steps).",
    },
    actions: {
      type: "array",
      // Empty allowed — "read this, click Next" steps.
      items: BATCH_ACTION_ITEM_SCHEMA,
      description:
        "Actions to execute when the user clicks Next. Same item schema as computer_batch.actions. " +
        "Empty array is valid for purely explanatory steps. Actions run sequentially and stop on first error.",
    },
  } as const;

  return [
    {
      name: "request_teach_access",
      description:
        "Request permission to guide the user through a task step-by-step with on-screen tooltips. " +
        "Use this INSTEAD OF request_access when the user wants to LEARN how to do something " +
        '(phrases like "teach me", "walk me through", "show me how", "help me learn"). ' +
        "On approval the main host app window hides and a fullscreen tooltip overlay appears. " +
        "You then call teach_step repeatedly; each call shows one tooltip and waits for the user to click Next. " +
        "Same app-allowlist semantics as request_access, but no clipboard/system-key flags. " +
        "Teach mode ends automatically when your turn ends.",
      inputSchema: {
        type: "object" as const,
        properties: {
          apps: {
            type: "array",
            items: { type: "string" },
            description:
              'Application display names (e.g. "Slack", "Calendar") or bundle identifiers. Resolved case-insensitively against installed apps.' +
              installedAppsHint,
          },
          reason: {
            type: "string",
            description:
              'What you will be teaching. Shown in the approval dialog as "The agent wants to guide you through {reason}". Keep it short and task-focused.',
          },
        },
        required: ["apps", "reason"],
      },
    },

    {
      name: "teach_step",
      description:
        "Show one guided-tour tooltip and wait for the user to click Next. On Next, execute the actions, " +
        "take a fresh screenshot, and return both — you do NOT need a separate screenshot call between steps. " +
        "The returned image shows the state after your actions ran; anchor the next teach_step against it. " +
        "IMPORTANT — the user only sees the tooltip during teach mode. Put ALL narration in `explanation`. " +
        "Text you emit outside teach_step calls is NOT visible until teach mode ends. " +
        "Pack as many actions as possible into each step's `actions` array — the user waits through " +
        "the whole round trip between clicks, so one step that fills a form beats five steps that fill one field each. " +
        "Returns {exited:true} if the user clicks Exit — do not call teach_step again after that. " +
        "Take an initial screenshot before your FIRST teach_step to anchor it.",
      inputSchema: {
        type: "object" as const,
        properties: teachStepProperties,
        required: ["explanation", "next_preview", "actions"],
      },
    },

    {
      name: "teach_batch",
      description:
        "Queue multiple teach steps in one tool call. Parallels computer_batch: " +
        "N steps → one model↔API round trip instead of N. Each step still shows a tooltip " +
        "and waits for the user's Next click, but YOU aren't waiting for a round trip between steps. " +
        "You can call teach_batch multiple times in one tour — treat each batch as one predictable " +
        "SEGMENT (typically: all the steps on one page). The returned screenshot shows the state " +
        "after the batch's final actions; anchor the NEXT teach_batch against it. " +
        "WITHIN a batch, all anchors and click coordinates refer to the PRE-BATCH screenshot " +
        "(same invariant as computer_batch) — for steps 2+ in a batch, either omit anchor " +
        "(centered tooltip) or target elements you know won't have moved. " +
        "Good pattern: batch 5 tooltips on page A (last step navigates) → read returned screenshot → " +
        "batch 3 tooltips on page B → done. " +
        "Returns {exited:true, stepsCompleted:N} if the user clicks Exit — do NOT call again after that; " +
        "{stepsCompleted, stepFailed, ...} if an action errors mid-batch; " +
        "otherwise {stepsCompleted, results:[...]} plus a final screenshot. " +
        "Fall back to individual teach_step calls when you need to react to each intermediate screenshot.",
      inputSchema: {
        type: "object" as const,
        properties: {
          steps: {
            type: "array",
            minItems: 1,
            items: {
              type: "object",
              properties: teachStepProperties,
              required: ["explanation", "next_preview", "actions"],
            },
            description:
              "Ordered steps. Validated upfront — a typo in step 5 errors before any tooltip shows.",
          },
        },
        required: ["steps"],
      },
    },
  ];
}
