#!/usr/bin/env node
import { runCliCall } from './cliCall.js'
import { runServer } from './server.js'
import { errorMessage } from './lib/errors.js'

const argv = process.argv.slice(2)

try {
  if (argv[0] === 'call') {
    // Read-only shell entry for hosts without an MCP client. One process per
    // call: grants survive via grantStore.ts, nothing else does.
    process.exitCode = await runCliCall(argv.slice(1))
  } else {
    await runServer()
  }
} catch (error) {
  process.stderr.write(`computer-use-windows failed: ${errorMessage(error)}\n`)
  process.exit(1)
}
