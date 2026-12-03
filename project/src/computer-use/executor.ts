import type {
  ComputerExecutor,
  DisplayGeometry,
  FrontmostApp,
  InstalledApp,
  OpenAppOutcome,
  ResolvePrepareCaptureResult,
  RunningApp,
  ScreenshotResult,
  TargetWindowInfo,
  WindowScreenshotResult,
} from '../vendor/computer-use-mcp/executor.js'
import { targetImageSize } from '../vendor/computer-use-mcp/imageResize.js'
import { sleep } from '../lib/sleep.js'
import { CLI_CU_CAPABILITIES, CLI_HOST_BUNDLE_ID } from './common.js'
import { getCoordinateGridEnabled, getImageResizeParams } from './gates.js'
import { callPythonHelper } from './pythonBridge.js'

const SCREENSHOT_JPEG_QUALITY = 0.75
const MOVE_SETTLE_MS = 50

type PythonDisplayGeometry = DisplayGeometry

type PythonResolvePrepareCaptureResult = ResolvePrepareCaptureResult

/**
 * Capture target for `screenshot`: the display's own pixel size, capped by the
 * vision budget. Never larger than the capture.
 *
 * Deliberately NOT multiplied by `scaleFactor`. That multiplication is a macOS
 * porting leftover — there `DisplayGeometry.width/height` are logical points, so
 * a Retina capture needs the factor to reach physical pixels. This backend
 * reports physical pixels (mss grabs them, and a PMv2-aware `GetWindowRect`
 * agrees), so multiplying upscales instead: a 1280x800 display was captured at
 * 1280x800 and then resampled to 1389x868 — interpolated pixels, bigger
 * payload, no extra detail. Screens large enough to hit the token budget were
 * unaffected, which is why this hid for so long.
 */
function screenshotTargetDims(width: number, height: number): [number, number] {
  // Budget read per capture so `COMPUTER_USE_IMAGE_MAX_*` can be changed without
  // a restart, and so `native` really means "hand over the raw capture".
  return targetImageSize(width, height, getImageResizeParams())
}

/**
 * Capture target for `zoom`. Magnification here is intentional: the tool exists
 * to make text the model could not read legible, and a 1:1 crop of an already
 * downsampled screenshot is exactly what it already could not read. Follows the
 * display scale factor, then the same vision budget applies.
 */
function zoomTargetDims(
  physicalW: number,
  physicalH: number,
  scaleFactor: number,
): [number, number] {
  return targetImageSize(
    Math.round(physicalW * scaleFactor),
    Math.round(physicalH * scaleFactor),
    getImageResizeParams(),
  )
}

function normalizeDisplayGeometry(display: PythonDisplayGeometry): DisplayGeometry {
  return {
    ...display,
    displayId: display.displayId ?? display.id,
    label: display.label ?? display.name,
  }
}

async function readClipboard(): Promise<string> {
  return callPythonHelper('read_clipboard', {})
}

async function writeClipboard(text: string): Promise<void> {
  await callPythonHelper('write_clipboard', { text })
}

async function typeViaClipboard(text: string): Promise<void> {
  let saved: string | undefined
  try {
    saved = await readClipboard()
  } catch {}

  try {
    await writeClipboard(text)
    await callPythonHelper('key', { keySequence: 'ctrl+v', repeat: 1 })
    await sleep(100)
  } finally {
    if (typeof saved === 'string') {
      try {
        await writeClipboard(saved)
      } catch {}
    }
  }
}

export function createCliExecutor(opts: {
  getMouseAnimationEnabled: () => boolean
}): ComputerExecutor {
  if (process.platform !== 'win32') {
    throw new Error(`createCliExecutor called on ${process.platform}. Computer control is Windows-only.`)
  }

  // Resolved per action, not captured at construction (the helper owns the
  // distance → duration math, so this stays one round trip). The value still
  // comes from process.env inherited at process start: editing the MCP config
  // requires a server restart; only an in-process env change would land on
  // the next click.
  const animate = (): boolean => opts.getMouseAnimationEnabled()

  return {
    capabilities: {
      ...CLI_CU_CAPABILITIES,
      hostBundleId: CLI_HOST_BUNDLE_ID,
    },

    async prepareForAction(allowlistBundleIds: string[]): Promise<string[]> {
      return callPythonHelper('prepare_for_action', { allowlistBundleIds })
    },

    async previewHideSet() {
      return callPythonHelper('preview_hide_set', {})
    },

    async getDisplaySize(displayId?: number): Promise<DisplayGeometry> {
      return normalizeDisplayGeometry(await callPythonHelper('get_display_size', { displayId }))
    },

    async listDisplays(): Promise<DisplayGeometry[]> {
      const displays = await callPythonHelper<PythonDisplayGeometry[]>('list_displays', {})
      return displays.map(display => normalizeDisplayGeometry(display))
    },

    async findWindowDisplays(bundleIds: string[]) {
      return callPythonHelper('find_window_displays', { bundleIds })
    },

    async resolvePrepareCapture(opts): Promise<ResolvePrepareCaptureResult> {
      const display = await this.getDisplaySize(opts.preferredDisplayId)
      const [targetW, targetH] = screenshotTargetDims(display.width, display.height)
      const result = await callPythonHelper<PythonResolvePrepareCaptureResult>('resolve_prepare_capture', {
        preferredDisplayId: opts.preferredDisplayId,
        // Forwarded so the helper can pick the display the granted apps are on
        // when nothing is pinned. Without these two the backend had no way to
        // honor `autoResolve` and always fell back to the primary display.
        autoResolve: opts.autoResolve,
        allowlistBundleIds: opts.allowedBundleIds,
        targetWidth: targetW,
        targetHeight: targetH,
        jpegQuality: SCREENSHOT_JPEG_QUALITY,
        coordGrid: getCoordinateGridEnabled(),
      })
      return {
        ...result,
        display: normalizeDisplayGeometry(result.display),
        resolvedDisplayId: result.resolvedDisplayId ?? result.displayId,
      }
    },

    async screenshot(opts): Promise<ScreenshotResult> {
      const display = await this.getDisplaySize(opts.displayId)
      const [targetW, targetH] = screenshotTargetDims(display.width, display.height)
      const result = await callPythonHelper<ScreenshotResult>('screenshot', {
        displayId: opts.displayId,
        targetWidth: targetW,
        targetHeight: targetH,
        jpegQuality: SCREENSHOT_JPEG_QUALITY,
        coordGrid: getCoordinateGridEnabled(),
      })
      return result
    },

    // x/y are virtual-screen ABSOLUTE pixels: the vendor layer already folded
    // the capture-time downsample ratio and added the display origin. The
    // helper feeds them straight to mss as grab({left, top}); do not add a
    // second transform here.
    async zoom(regionPhysical, _allowedBundleIds, displayId) {
      const display = await this.getDisplaySize(displayId)
      const [outW, outH] = zoomTargetDims(regionPhysical.w, regionPhysical.h, display.scaleFactor)
      return callPythonHelper('zoom', {
        x: regionPhysical.x,
        y: regionPhysical.y,
        width: regionPhysical.w,
        height: regionPhysical.h,
        targetWidth: outW,
        targetHeight: outH,
      })
    },

    async key(keySequence: string, repeat?: number): Promise<void> {
      await callPythonHelper('key', { keySequence, repeat: repeat ?? 1 })
    },

    async holdKey(keyNames: string[], durationMs: number): Promise<void> {
      await callPythonHelper('hold_key', { keyNames, durationMs })
    },

    async type(text: string, opts2: { viaClipboard: boolean }): Promise<void> {
      if (opts2.viaClipboard) {
        await typeViaClipboard(text)
        return
      }
      await callPythonHelper('type', { text })
    },

    readClipboard,
    writeClipboard,

    async click(x, y, button, count, modifiers): Promise<void> {
      await callPythonHelper('click', { x, y, button, count, modifiers, animate: animate() })
      await sleep(MOVE_SETTLE_MS)
    },

    async mouseDown(): Promise<void> {
      await callPythonHelper('mouse_down', {})
    },

    async mouseUp(): Promise<void> {
      await callPythonHelper('mouse_up', {})
    },

    async getCursorPosition(): Promise<{ x: number; y: number }> {
      return callPythonHelper('cursor_position', {})
    },

    async drag(from, to): Promise<void> {
      await callPythonHelper('drag', { from, to, animate: animate() })
      await sleep(MOVE_SETTLE_MS)
    },

    async moveMouse(x, y): Promise<void> {
      await callPythonHelper('move_mouse', { x, y, animate: animate() })
      await sleep(MOVE_SETTLE_MS)
    },

    async scroll(x, y, dx, dy): Promise<void> {
      await callPythonHelper('scroll', { x, y, deltaX: dx, deltaY: dy, animate: animate() })
    },

    async getFrontmostApp(): Promise<FrontmostApp | null> {
      return callPythonHelper('frontmost_app', {})
    },

    async appUnderPoint(x, y) {
      return callPythonHelper('app_under_point', { x, y })
    },

    async listInstalledApps(): Promise<InstalledApp[]> {
      return callPythonHelper('list_installed_apps', {})
    },

    async listRunningApps(): Promise<RunningApp[]> {
      return callPythonHelper('list_running_apps', {})
    },

    async openApp(bundleId: string): Promise<OpenAppOutcome> {
      return callPythonHelper<OpenAppOutcome>('open_app', { bundleId })
    },

    // ── Background-window mode ──────────────────────────────────────────
    // Coordinates are CLIENT pixels of the bound app's window (scaleCoord
    // produced them from the window screenshot's origin/size). The helper
    // re-resolves the current hwnd by bundleId on every call — no hwnd
    // travels through this layer — and none of these commands touch the
    // real cursor, keyboard or focus.

    async resolveTargetWindow(bundleId: string, windowTitle?: string) {
      return callPythonHelper('resolve_target_window', { bundleId, windowTitle })
    },

    async listWindows(bundleId?: string) {
      return callPythonHelper('list_windows', { bundleId })
    },

    async windowScreenshot(opts): Promise<WindowScreenshotResult> {
      const resolved = await callPythonHelper<TargetWindowInfo>('resolve_target_window', {
        bundleId: opts.bundleId,
        windowTitle: opts.windowTitle,
      })
      // Target the CROP, not the whole client area. A zoom region is captured
      // at native client pixels; sizing it by the full-window budget upscaled
      // it with LANCZOS (a 520x310 region became ~1389x995 — blurry and huge).
      const regionW = opts.region?.w ?? resolved.clientWidth
      const regionH = opts.region?.h ?? resolved.clientHeight
      const [targetW, targetH] = screenshotTargetDims(regionW, regionH)
      return callPythonHelper('window_screenshot', {
        bundleId: opts.bundleId,
        windowTitle: opts.windowTitle,
        region: opts.region
          ? { x: opts.region.x, y: opts.region.y, width: opts.region.w, height: opts.region.h }
          : undefined,
        targetWidth: opts.targetWidth ?? targetW,
        targetHeight: opts.targetHeight ?? targetH,
        coordGrid: opts.coordGrid ?? getCoordinateGridEnabled(),
      })
    },

    async windowClick(
      bundleId,
      x,
      y,
      button,
      count,
      modifiers,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_click', {
        bundleId,
        x,
        y,
        button,
        count,
        modifiers,
        windowTitle,
      })
      await sleep(MOVE_SETTLE_MS)
    },

    async windowType(
      bundleId: string,
      text: string,
      textEncoding?: 'auto' | 'utf16' | 'mbcs',
      windowTitle?: string,
    ): Promise<void> {
      // No clipboard fast path here: ctrl+v is posted to the target window and
      // types whatever is in the SHARED clipboard, but the user is actively
      // using it — stashing/overwriting their clipboard for a multiline paste is
      // background mode's cardinal sin. WM_CHAR encoding, most-specific first:
      // The caller (handleType → resolveTextEncoding) already applied
      // per-call argument > COMPUTER_USE_TEXT_ENCODING env > "auto". "mbcs"
      // overrides for wrappers that register a Unicode class around an ANSI
      // core (xcgui) — there UTF-16 code units arrive reinterpreted as DBCS
      // bytes and CJK turns to garbage. env is read per tool call there, not
      // here, so the precedence has ONE implementation.
      await callPythonHelper('window_type', {
        bundleId,
        text,
        encoding: textEncoding ?? 'auto',
        windowTitle,
      })
    },

    async windowKey(
      bundleId: string,
      keySequence: string,
      repeat?: number,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_key', {
        bundleId,
        keySequence,
        repeat: repeat ?? 1,
        windowTitle,
      })
    },

    async windowHoldKey(
      bundleId: string,
      keyNames: string[],
      durationMs: number,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_hold_key', { bundleId, keyNames, durationMs, windowTitle })
    },

    async windowScroll(
      bundleId: string,
      x: number,
      y: number,
      dx: number,
      dy: number,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_scroll', {
        bundleId,
        x,
        y,
        deltaX: dx,
        deltaY: dy,
        windowTitle,
      })
    },

    async windowDrag(bundleId, from, to, windowTitle?: string): Promise<void> {
      await callPythonHelper('window_drag', { bundleId, from, to, windowTitle })
      await sleep(MOVE_SETTLE_MS)
    },

    async windowMoveMouse(
      bundleId: string,
      x: number,
      y: number,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_move', { bundleId, x, y, windowTitle })
      await sleep(MOVE_SETTLE_MS)
    },

    async windowMouseDown(
      bundleId: string,
      x?: number,
      y?: number,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_mouse_down', { bundleId, x, y, windowTitle })
    },

    async windowMouseUp(
      bundleId: string,
      x?: number,
      y?: number,
      windowTitle?: string,
    ): Promise<void> {
      await callPythonHelper('window_mouse_up', { bundleId, x, y, windowTitle })
    },

    async uiaInvoke(
      bundleId: string,
      x: number,
      y: number,
      windowTitle?: string,
      action?: 'default' | 'invoke' | 'select' | 'expand' | 'collapse' | 'toggle',
    ): Promise<void> {
      await callPythonHelper('uia_invoke', {
        bundleId,
        x,
        y,
        windowTitle,
        action: action ?? 'default',
      })
      await sleep(MOVE_SETTLE_MS)
    },

    async uiaSetValue(
      bundleId: string,
      x: number,
      y: number,
      text: string,
      windowTitle?: string,
      append?: boolean,
    ): Promise<void> {
      await callPythonHelper('uia_set_value', {
        bundleId,
        x,
        y,
        text,
        windowTitle,
        append: append === true,
      })
    },
  }
}

export async function unhideComputerUseApps(_bundleIds: readonly string[]): Promise<void> {
  return
}
