import type { CuSubGates } from './types.js'

export const ALL_SUB_GATES_ON: CuSubGates = {
  pixelValidation: false,
  clipboardPasteMultiline: true,
  mouseAnimation: true,
  focusBeforeAction: true,
  autoTargetDisplay: true,
  clipboardGuard: true,
  backgroundWindow: false,
}

export const ALL_SUB_GATES_OFF: CuSubGates = {
  pixelValidation: false,
  clipboardPasteMultiline: false,
  mouseAnimation: false,
  focusBeforeAction: false,
  autoTargetDisplay: false,
  clipboardGuard: false,
  backgroundWindow: false,
}
