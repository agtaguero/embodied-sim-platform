// Install exactly the committed npm lock, using cached tarballs before a registry.
const { cpSync, existsSync, mkdirSync } = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

function install(cache, seed, mirror) {
  const offline = process.env.SIM_BUILD_OFFLINE === '1'
  const contents = path.join(cache, '_cacache/content-v2')
  mkdirSync(contents, { recursive: true })
  if (existsSync(seed)) cpSync(seed, contents, { recursive: true, force: offline })
  const official = 'https://registry.npmjs.org/'
  const registries = offline ? [official] : [...new Set([mirror || official, official])]
  for (const registry of registries) {
    const result = spawnSync('npm', ['ci', offline ? '--offline' : '--prefer-offline', '--no-audit', '--no-fund',
      '--replace-registry-host=npmjs', '--cache', cache, '--registry', registry], { encoding: 'utf8' })
    if (result.error) throw result.error
    process.stdout.write(result.stdout)
    process.stderr.write(result.stderr)
    if (result.status === 0) return
    const unavailable = /\b(ENOTFOUND|EAI_AGAIN|ECONNRESET|ECONNREFUSED|ETIMEDOUT|E40[0348]|E429|E50[0234]|FETCH_ERROR)\b/.test(result.stderr)
    if (registry === official || !unavailable || /\bEINTEGRITY\b/.test(result.stderr)) {
      throw new Error('npm ci failed for the locked dependency set')
    }
  }
}

if (require.main === module) install(process.argv[2], process.argv[3], process.env.NPM_MIRROR)
