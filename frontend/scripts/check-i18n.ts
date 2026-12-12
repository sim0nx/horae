/** Fails when a view uses a text that is missing in src/i18n/en.ts, or a text there is used nowhere. Keys built at run time are matched by their fixed start. */
import { globSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import en from '../src/i18n/en'

const root = fileURLToPath(new URL('../src/', import.meta.url))
const source = globSync(['**/*.vue', '**/*.ts'], { cwd: root })
  .filter((file) => !file.startsWith('i18n/') && !file.startsWith('api/schema'))
  .map((file) => readFileSync(root + file, 'utf8'))
  .join('\n')

const keys: string[] = []
const walk = (node: object, prefix: string): void => {
  for (const [name, value] of Object.entries(node) as [string, unknown][]) {
    if (typeof value === 'string') keys.push(prefix + name)
    else if (typeof value === 'object' && value !== null) walk(value, `${prefix}${name}.`)
  }
}
walk(en, '')

const literals = new Set([...source.matchAll(/['"`]([a-z][\w-]*(?:\.[\w-]+)+)['"`]/gi)].map((match) => match[1]))
const dynamic = [...new Set([...source.matchAll(/`([a-z][\w-]*(?:\.[\w-]+)*\.)\$\{/gi)].map((match) => match[1]))]
const called = [...source.matchAll(/\bt\(\s*'([^']+)'/g)].map((match) => match[1])

const missing = [...new Set(called)].filter((key) => !keys.includes(key))
const unused = keys.filter((key) => !literals.has(key) && !dynamic.some((prefix) => key.startsWith(prefix)))
for (const key of missing) console.error(`missing: ${key}`)
for (const key of unused) console.error(`unused: ${key}`)
if (missing.length || unused.length) process.exit(1)
