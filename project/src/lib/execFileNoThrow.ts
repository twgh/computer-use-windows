import { execFile } from 'node:child_process'

export function execFileNoThrow(
  file: string,
  args: string[],
  options: {
    input?: string
    useCwd?: boolean
    env?: NodeJS.ProcessEnv
    /** Kill the child after this many ms. Undefined = no timeout. */
    timeoutMs?: number
  } = {},
): Promise<{ code: number; stdout: string; stderr: string; timedOut: boolean }> {
  return new Promise(resolve => {
    const child = execFile(
      file,
      args,
      {
        cwd: options.useCwd === false ? undefined : process.cwd(),
        encoding: 'utf8',
        maxBuffer: 32 * 1024 * 1024,
        ...(options.env ? { env: options.env } : {}),
        ...(options.timeoutMs !== undefined ? { timeout: options.timeoutMs } : {}),
      },
      (error, stdout, stderr) => {
        const err = error as (NodeJS.ErrnoException & { killed?: boolean }) | null
        const code = typeof err?.code === 'number'
          ? (err.code as unknown as number)
          : error
            ? 1
            : 0
        // execFile reports its timeout as a kill; keep the flag explicit so a
        // caller can distinguish "helper hung" from "helper exited non-zero".
        const timedOut = Boolean(err?.killed)
        resolve({ code, stdout: stdout ?? '', stderr: stderr ?? '', timedOut })
      },
    )

    if (options.input !== undefined) {
      child.stdin?.end(options.input)
    }
  })
}
