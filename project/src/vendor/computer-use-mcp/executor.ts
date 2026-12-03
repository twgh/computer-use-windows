/** Outcome of `openApp` — see the executor method for the semantics. */
export type OpenAppOutcome = "focused" | "present" | "launched"

export interface DisplayGeometry {
  id?: number
  displayId?: number
  width: number
  height: number
  scaleFactor: number
  originX: number
  originY: number
  isPrimary?: boolean
  name?: string
  label?: string
}

export interface ScreenshotResult {
  base64: string
  width: number
  height: number
  displayWidth: number
  displayHeight: number
  displayId?: number
  originX: number
  originY: number
}

export interface FrontmostApp {
  bundleId: string
  displayName: string
  /** Windows only: the frontmost process runs elevated (as administrator). */
  elevated?: boolean
  /** Windows only: the computer-use helper process itself runs elevated. */
  selfElevated?: boolean
}

/** The currently resolved target window of background mode. */
export interface TargetWindowInfo {
  bundleId: string
  title: string
  /** Title substring the caller used to pick this window (echoed back). */
  windowTitle?: string | null
  pid: number
  elevated: boolean
  selfElevated: boolean
  /** Client-area origin in virtual-screen coordinates. */
  clientOriginX: number
  clientOriginY: number
  clientWidth: number
  clientHeight: number
}

/** One visible window as reported by `list_windows` (read-only discovery). */
export interface WindowListEntry {
  title: string
  bundleId: string
  displayName: string
  minimized: boolean
  bounds: { x: number; y: number; width: number; height: number }
}

/** Screenshot of the target window's client area, with its capture tier. */
export interface WindowScreenshotResult extends ScreenshotResult {
  /** Which tier produced the image (`wgc` = Windows Graphics Capture fallback). */
  source: 'printwindow' | 'wgc'
  /** Present when the capture was cropped. `displayWidth/Height` still describe
   *  the WHOLE client area (the frame window_* commands consume), so a cropped
   *  result must never be stored as `lastScreenshot` / a coordinate anchor. */
  region?: { x: number; y: number; width: number; height: number } | null
  clientWidth: number
  clientHeight: number
  /** Client-area origin in virtual-screen coordinates (mirrors originX/Y). */
  clientOriginX: number
  clientOriginY: number
}

export interface RunningApp {
  bundleId: string
  displayName: string
}

export interface InstalledApp {
  bundleId: string
  displayName: string
  path: string
  iconDataUrl?: string
}

export interface ResolvePrepareCaptureResult extends ScreenshotResult {
  hidden: string[]
  display: DisplayGeometry
  resolvedDisplayId?: number
  captureError?: string
}

export interface ComputerExecutor {
  capabilities: {
    screenshotFiltering: 'native' | 'none'
    platform: 'win32'
    hostBundleId: string
    teachMode?: boolean
  }
  prepareForAction(allowlistBundleIds: string[], displayId?: number): Promise<string[]>
  previewHideSet(allowlistBundleIds: string[], displayId?: number): Promise<Array<{ bundleId: string; displayName: string }>>
  getDisplaySize(displayId?: number): Promise<DisplayGeometry>
  listDisplays(): Promise<DisplayGeometry[]>
  findWindowDisplays(bundleIds: string[]): Promise<Array<{ bundleId: string; displayIds: number[] }>>
  resolvePrepareCapture(opts: {
    allowedBundleIds: string[]
    preferredDisplayId?: number
    autoResolve: boolean
    focusBeforeAction?: boolean
  }): Promise<ResolvePrepareCaptureResult>
  screenshot(opts: { allowedBundleIds: string[]; displayId?: number }): Promise<ScreenshotResult>
  zoom(
    regionLogical: { x: number; y: number; w: number; h: number },
    allowedBundleIds: string[],
    displayId?: number,
  ): Promise<{ base64: string; width: number; height: number }>
  key(keySequence: string, repeat?: number): Promise<void>
  holdKey(keyNames: string[], durationMs: number): Promise<void>
  type(text: string, opts: { viaClipboard: boolean }): Promise<void>
  click(
    x: number,
    y: number,
    button: 'left' | 'right' | 'middle',
    count: 1 | 2 | 3,
    modifiers?: string[],
  ): Promise<void>
  drag(
    from: { x: number; y: number } | undefined,
    to: { x: number; y: number },
  ): Promise<void>
  moveMouse(x: number, y: number): Promise<void>
  scroll(x: number, y: number, deltaX: number, deltaY: number): Promise<void>
  mouseDown(): Promise<void>
  mouseUp(): Promise<void>
  getCursorPosition(): Promise<{ x: number; y: number }>
  getFrontmostApp(): Promise<FrontmostApp | null>
  appUnderPoint(x: number, y: number): Promise<FrontmostApp | null>
  listInstalledApps(): Promise<InstalledApp[]>
  getAppIcon?(path: string): Promise<string | undefined>
  listRunningApps(): Promise<RunningApp[]>
  /**
   * Bring the app to the front, launching it only if it has no window.
   *
   * `"focused"` — an existing window came forward. `"present"` — the app has a
   * window but the OS refused to raise it (a background process cannot steal
   * focus). `"launched"` — a new process started. `void` — the host cannot
   * distinguish, and the tool layer must not claim more than "requested".
   */
  openApp(bundleId: string): Promise<OpenAppOutcome | void>
  readClipboard(): Promise<string>
  writeClipboard(text: string): Promise<void>

  // ── Background-window mode ────────────────────────────────────────────
  // Input is posted to the app's own window and capture reads the window's
  // client area, so the user keeps the real mouse and keyboard. Coordinates
  // are CLIENT pixels — scaleCoord produces them because the window
  // screenshot reports origin = client origin and displayWidth/Height =
  // client size, exactly like a monitor capture reports its monitor. Every
  // method resolves the current window by bundleId on the helper side (no
  // hwnd caching — the app under test gets rebuilt and relaunched, so hwnds
  // churn by design).

  /** Current best window of the app. Throws when none is visible.
   *  `windowTitle` is an optional case-insensitive substring filter, so an app
   *  with several windows can be bound to a specific one. */
  resolveTargetWindow(bundleId: string, windowTitle?: string): Promise<TargetWindowInfo>
  /** Visible windows (including minimized) of one app, or of every app when
   *  `bundleId` is omitted. Read-only: used to discover `window_title` values. */
  listWindows(bundleId?: string): Promise<WindowListEntry[]>
  /** Client-area capture; `region` (client px) crops before budget resize. */
  windowScreenshot(opts: {
    bundleId: string
    windowTitle?: string
    region?: { x: number; y: number; w: number; h: number }
    targetWidth?: number
    targetHeight?: number
    coordGrid?: boolean
  }): Promise<WindowScreenshotResult>
  windowClick(
    bundleId: string,
    x: number,
    y: number,
    button: 'left' | 'right' | 'middle',
    count: 1 | 2 | 3,
    modifiers?: string[],
    windowTitle?: string,
  ): Promise<void>
  windowType(
    bundleId: string,
    text: string,
    textEncoding?: 'auto' | 'utf16' | 'mbcs',
    windowTitle?: string,
  ): Promise<void>
  windowKey(bundleId: string, keySequence: string, repeat?: number, windowTitle?: string): Promise<void>
  windowHoldKey(
    bundleId: string,
    keyNames: string[],
    durationMs: number,
    windowTitle?: string,
  ): Promise<void>
  windowScroll(
    bundleId: string,
    x: number,
    y: number,
    deltaX: number,
    deltaY: number,
    windowTitle?: string,
  ): Promise<void>
  windowDrag(
    bundleId: string,
    from: { x: number; y: number } | undefined,
    to: { x: number; y: number },
    windowTitle?: string,
  ): Promise<void>
  windowMoveMouse(bundleId: string, x: number, y: number, windowTitle?: string): Promise<void>
  windowMouseDown(bundleId: string, x?: number, y?: number, windowTitle?: string): Promise<void>
  windowMouseUp(bundleId: string, x?: number, y?: number, windowTitle?: string): Promise<void>
  /** Explicit UI Automation channel: invoke the control at CLIENT px (x, y).
   *  Pure user-mode COM; needed for WPF/XAML apps that ignore posted messages.
   *  Throws when the optional `comtypes` package is missing or the control
   *  exposes no Invoke/DoDefaultAction pattern. */
  uiaInvoke(
    bundleId: string,
    x: number,
    y: number,
    windowTitle?: string,
    action?: 'default' | 'invoke' | 'select' | 'expand' | 'collapse' | 'toggle',
  ): Promise<void>
  /** Explicit UIA channel: set the value of the control at CLIENT px (x, y).
   *  ValuePattern has no caret, so this REPLACES the field unless `append` is
   *  true (read CurrentValue first, then concatenate). */
  uiaSetValue(
    bundleId: string,
    x: number,
    y: number,
    text: string,
    windowTitle?: string,
    append?: boolean,
  ): Promise<void>
}
