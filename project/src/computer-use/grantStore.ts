import { mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'

import type { AppGrant, CuAppPermTier, CuGrantFlags } from '../vendor/computer-use-mcp/types.js'
import { DEFAULT_GRANT_FLAGS } from '../vendor/computer-use-mcp/types.js'
import { logWarn } from '../lib/log.js'

/**
 * Cross-process persistence for CLI `request_access` grants.
 *
 * `computer_batch` cannot carry `request_access` and the CLI is a fresh
 * process per call, so the "grant → screenshot → inspect" chain only works if
 * the allowlist outlives the process that granted it. The file is written by
 * exactly one path — a successful CLI `request_access` — and read at every CLI
 * startup to seed the session context. The MCP server never touches it: its
 * session-scoped allowlist is deliberately not persistent.
 *
 * This is the ONLY new infrastructure the CLI entry needs. Coordinate anchors
 * stay unpersisted on purpose: `cursor_position` degrades to logical points
 * without a screenshot blob, which is documented CLI behaviour, and persisting
 * dims alone would add a stale-frame failure mode for zero gain.
 *
 * Trusted input, bounded parsing: the file lives next to `computer-use.lock`
 * in a single-user local config dir, but a corrupt or hand-edited file must
 * degrade to "no grants" rather than crash the CLI — same policy as the lock
 * reader.
 */

const GRANT_FILENAME = 'grants.json'

/** Default: grants go stale after 30 minutes so a window granted last week
 *  is not forever grantable from the CLI. `COMPUTER_USE_GRANT_TTL_SECS=0`
 *  disables expiry entirely (troubleshooting only). */
const DEFAULT_TTL_SECS = 30 * 60

const VALID_TIERS: ReadonlySet<string> = new Set(['read', 'click', 'full'])

type GrantFile = {
  version: 1
  grantedAt: number
  apps: AppGrant[]
  flags: CuGrantFlags
}

/** What `createSessionContext` is seeded with after a valid read. */
export type GrantSeed = {
  allowedApps: AppGrant[]
  grantFlags: CuGrantFlags
}

/**
 * Where the grants file lives. `COMPUTER_USE_GRANT_FILE` overrides the whole
 * path — how the test suite points the store at `%TEMP%` instead of writing
 * the developer's real grant state, and how a user can relocate it.
 */
function getGrantFilePath(): string {
  const override = process.env.COMPUTER_USE_GRANT_FILE?.trim()
  if (override) return override
  return join(homedir(), '.computer-use-windows', GRANT_FILENAME)
}

function readGrantTtlSecs(): number {
  const raw = process.env.COMPUTER_USE_GRANT_TTL_SECS?.trim()
  if (!raw) return DEFAULT_TTL_SECS
  const parsed = Number(raw)
  if (!Number.isFinite(parsed) || parsed < 0) {
    logWarn(
      '[computer-use] ignoring %s=%s (expected a non-negative number of seconds); using %d.',
      'COMPUTER_USE_GRANT_TTL_SECS',
      raw,
      DEFAULT_TTL_SECS,
    )
    return DEFAULT_TTL_SECS
  }
  return Math.floor(parsed)
}

function parseApp(value: unknown): AppGrant | undefined {
  if (typeof value !== 'object' || value === null) return undefined
  const app = value as Record<string, unknown>
  if (typeof app.bundleId !== 'string' || typeof app.displayName !== 'string') return undefined
  if (typeof app.grantedAt !== 'number') return undefined
  if (app.tier !== undefined && (typeof app.tier !== 'string' || !VALID_TIERS.has(app.tier))) {
    return undefined
  }
  return {
    bundleId: app.bundleId,
    displayName: app.displayName,
    grantedAt: app.grantedAt,
    ...(app.tier !== undefined && { tier: app.tier as CuAppPermTier }),
  }
}

function parseGrantFile(raw: string): GrantFile | undefined {
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (parsed.version !== 1 || typeof parsed.grantedAt !== 'number') return undefined
    if (!Array.isArray(parsed.apps)) return undefined
    const apps: AppGrant[] = []
    for (const entry of parsed.apps) {
      const app = parseApp(entry)
      if (!app) return undefined
      apps.push(app)
    }
    const flags = { ...DEFAULT_GRANT_FLAGS }
    if (typeof parsed.flags === 'object' && parsed.flags !== null) {
      for (const key of Object.keys(DEFAULT_GRANT_FLAGS) as Array<keyof CuGrantFlags>) {
        const value = (parsed.flags as Record<string, unknown>)[key]
        if (typeof value === 'boolean') flags[key] = value
      }
    }
    return { version: 1, grantedAt: parsed.grantedAt, apps, flags }
  } catch {
    return undefined
  }
}

/**
 * Read + validate + TTL-check the grants file. Anything unreadable, malformed
 * or expired → `undefined`, which `createSessionContext` treats as an empty
 * allowlist. Expiry uses the file-level `grantedAt`: every successful
 * `request_access` rewrites the whole file, so it is also the age of the
 * newest grant.
 */
export async function loadGrantSeed(): Promise<GrantSeed | undefined> {
  let raw: string
  try {
    raw = await readFile(getGrantFilePath(), 'utf8')
  } catch {
    return undefined
  }
  const file = parseGrantFile(raw)
  if (!file) {
    logWarn('[computer-use] ignoring malformed %s; call request_access again.', getGrantFilePath())
    return undefined
  }
  const ttlSecs = readGrantTtlSecs()
  if (ttlSecs > 0 && Date.now() - file.grantedAt > ttlSecs * 1000) {
    logWarn(
      '[computer-use] grants in %s expired (older than %ds); call request_access again.',
      getGrantFilePath(),
      ttlSecs,
    )
    return undefined
  }
  return { allowedApps: file.apps, grantFlags: file.flags }
}

/**
 * Persist the merged allowlist after a successful CLI `request_access`. The
 * seed (if any) is already merged into `context` by `bindSessionContext`, so
 * writing the current state preserves previously granted apps — no
 * read-modify-write race, one writer, whole-file replace.
 *
 * Atomic via temp file + rename in the same directory. Best-effort: a failed
 * write must not turn a granted session into a tool error — the grant holds
 * for THIS process either way, so a warning is the honest signal that the
 * NEXT process will start from an empty allowlist.
 */
export async function saveGrantSeed(apps: readonly AppGrant[], flags: CuGrantFlags): Promise<void> {
  if (apps.length === 0) return
  const path = getGrantFilePath()
  const payload: GrantFile = {
    version: 1,
    grantedAt: Date.now(),
    apps: apps.map(app => ({ ...app })),
    flags: { ...flags },
  }
  try {
    await mkdir(dirname(path), { recursive: true })
    const tmp = `${path}.tmp-${process.pid}`
    await writeFile(tmp, JSON.stringify(payload, null, 2))
    await rename(tmp, path)
  } catch (error) {
    logWarn(
      '[computer-use] could not persist grants to %s (%s) — the next CLI process starts without them.',
      path,
      error instanceof Error ? error.message : String(error),
    )
  }
}
