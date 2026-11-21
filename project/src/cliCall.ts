/**
 * The `call` subcommand — a READ-ONLY escape hatch for hosts that have a
 * shell but no MCP client: look at the screen, bring an app forward, debug
 * why the MCP server misbehaves. Not an MCP replacement and not a path to
 * daily operation.
 *
 * Two things make a short-lived process model viable here, and both are
 * deliberate boundaries:
 *
 * 1. The tool set is hardcoded to five no-input tools. Anything that injects
 *    input or needs a coordinate anchor (clicks, keys, batch) is refused at
 *    THIS layer, before a runtime or executor is ever built. The MCP tool
 *    list can grow; this set cannot — that drift is the feature, not a bug.
 * 2. Grants persist via `grantStore.ts` because the chain "request_access →
 *    screenshot" spans processes. Everything else (last-screenshot blob,
 *    display pinning) stays process-local; the documented degradations are
 *    logical-point `cursor_position` and a path-only screenshot image.
 *
 * stdout carries ONE single-line JSON envelope: `{ isError, content }` with
 * every text block verbatim and image blocks dropped (`finalizeToolResult`
 * only strips the closure-stash payload — the content image block is how
 * MCP clients see the picture, so the CLI has to drop it itself). Usage and
 * parse errors go to stderr with an empty stdout, exit code 1; a tool-level
 * error keeps its envelope but still exits 1.
 */

import { releaseComputerUseLock } from './computer-use/computerUseLock.js'
import { loadGrantSeed, saveGrantSeed } from './computer-use/grantStore.js'
import { errorMessage } from './lib/errors.js'
import { createComputerUseRuntime, type CuToolReply } from './runtime.js'

/**
 * The CLI surface. `release_lock` is NOT here even though it is safe — the
 * entry releases the lock itself in a `finally`, and offering lock
 * management to a shell one-liner buys nothing.
 */
const CLI_TOOLS: ReadonlySet<string> = new Set([
  'request_access',
  'screenshot',
  'list_granted_applications',
  'cursor_position',
  'open_application',
])

/** Flags set by presence alone; every other `--flag` consumes a value. */
const BOOLEAN_FLAGS: ReadonlySet<string> = new Set([
  'save-to-disk',
  'clipboard-read',
  'clipboard-write',
  'system-key-combos',
])

type ParsedCall = { tool: string; args: Record<string, unknown> }

/**
 * `call <tool> [--flag value ...] [--args '<json>']`. Hyphenated flags map to
 * the tools' underscored parameter names (`--save-to-disk` → `save_to_disk`).
 * `--args` merges raw JSON underneath the explicit flags, covering parameters
 * no command-line flag reaches. Returns an error string instead of throwing
 * so every refusal stays on stderr with an empty stdout.
 */
function parseCallArgv(argv: string[]): ParsedCall | string {
  const [tool, ...rest] = argv
  if (!tool) {
    return (
      'usage: node cli.js call <tool> [--flag value ...] [--args <json>]\n' +
      `tools: ${[...CLI_TOOLS].sort().join(', ')}`
    )
  }
  if (!CLI_TOOLS.has(tool)) {
    return (
      `"${tool}" is not available over the CLI. The shell entry is read-only: ` +
      `${[...CLI_TOOLS].sort().join(', ')}. Clicking, typing and batching need the MCP server.`
    )
  }

  const args: Record<string, unknown> = {}
  for (let i = 0; i < rest.length; i++) {
    const token = rest[i]
    if (!token.startsWith('--')) {
      return `unexpected argument "${token}" — pass flags as --name value`
    }
    const flag = token.slice(2)
    if (flag === 'args') {
      const raw = rest[++i]
      if (raw === undefined) return '--args requires a JSON string'
      let parsed: unknown
      try {
        parsed = JSON.parse(raw)
      } catch {
        return `--args is not valid JSON: ${raw}`
      }
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        return '--args must be a JSON object'
      }
      Object.assign(args, parsed)
      continue
    }
    const key = flag.replaceAll('-', '_')
    if (BOOLEAN_FLAGS.has(flag)) {
      args[key] = true
      continue
    }
    if (key === 'apps') {
      // Variadic until the next --flag: app display names contain spaces, and
      // quoting three of them per call is exactly the friction this entry
      // exists to avoid.
      const names: string[] = []
      while (i + 1 < rest.length && !rest[i + 1].startsWith('--')) {
        names.push(rest[++i])
      }
      if (names.length === 0) return '--apps requires at least one application name'
      args.apps = names
      continue
    }
    const value = rest[++i]
    if (value === undefined || value.startsWith('--')) {
      return `--${flag} requires a value`
    }
    args[key] = value
  }
  return { tool, args }
}

/**
 * Drop image blocks — tens of megabytes of base64 the shell caller cannot
 * render — and say so. The note goes BEFORE the trailing `[COORD FRAME]`
 * block so the frame stays last, matching the MCP transport's invariant.
 */
function renderReply(reply: CuToolReply): string {
  // The SDK infers content from a zod schema; through Omit its iterator type
  // collapses to unknown, so iterate over an explicit block shape.
  const contentBlocks = (reply.content ?? []) as Array<{
    type: string
    text?: string
    data?: string
  }>
  const blocks: Array<Record<string, unknown>> = []
  let omittedChars = 0
  for (const block of contentBlocks) {
    if (block.type === 'image' && typeof block.data === 'string') {
      omittedChars += block.data.length
      continue
    }
    blocks.push({ ...block })
  }
  if (omittedChars > 0) {
    const note = {
      type: 'text',
      text:
        `[image omitted by the CLI: ${omittedChars} base64 chars of JPEG are not printed. ` +
        `Re-run "screenshot --save-to-disk" to write it to a file, then open that path.]`,
    }
    const last = blocks.at(-1) as { type?: string; text?: string } | undefined
    if (last?.type === 'text' && last.text?.startsWith('[COORD FRAME]')) {
      blocks.splice(blocks.length - 1, 0, note)
    } else {
      blocks.push(note)
    }
  }
  return JSON.stringify({ isError: reply.isError === true, content: blocks })
}

/**
 * Returns the process exit code: 0 on a successful tool call, 1 for a
 * tool-level error or any refusal/throw. Lock release happens in a `finally`
 * — the short process hands the desktop lock straight back instead of
 * leaving it to PID-liveness recovery; it is a no-op when nothing was held
 * (the defer tools never acquire).
 */
export async function runCliCall(argv: string[]): Promise<number> {
  const parsed = parseCallArgv(argv)
  if (typeof parsed === 'string') {
    process.stderr.write(`computer-use-windows call: ${parsed}\n`)
    return 1
  }
  const { tool, args } = parsed

  try {
    const runtime = await createComputerUseRuntime(await loadGrantSeed())
    let reply: CuToolReply
    try {
      reply = await runtime.invoke(tool, args)
      // `bindSessionContext` has already merged any seed grants into the
      // context, so this write carries forward previously granted apps.
      if (tool === 'request_access' && reply.isError !== true) {
        await saveGrantSeed(runtime.context.getAllowedApps(), runtime.context.getGrantFlags())
      }
    } finally {
      await releaseComputerUseLock()
    }
    process.stdout.write(renderReply(reply) + '\n')
    return reply.isError === true ? 1 : 0
  } catch (error) {
    process.stderr.write(`computer-use-windows call failed: ${errorMessage(error)}\n`)
    return 1
  }
}
