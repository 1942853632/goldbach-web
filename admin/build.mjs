import { build, context } from 'esbuild'
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'

// The release runner ships deploy/ directly. Keep an offline, reproducible bundle
// beside the Python app and verify it against the TypeScript source in CI.
const outdir = resolve('../deploy/admin')
const options = {
  entryPoints: { console: 'src/main.tsx' }, outdir,
  bundle: true, minify: true, format: 'esm', target: 'es2022',
  charset: 'utf8', legalComments: 'eof', write: false,
  define: { 'process.env.NODE_ENV': '"production"' },
}
const checking = process.argv.includes('--check')
async function emit(path, bytes) {
  if (checking) {
    const prev = await readFile(path, 'utf8')
    if (prev.replaceAll('\r\n', '\n') !== bytes) throw Error('Stale ' + path + ' — run npm run build in admin/')
  } else await writeFile(path, bytes)
}
async function publish(result) {
  if (result.errors.length) return
  await mkdir(outdir, { recursive: true })
  await Promise.all(result.outputFiles.map(file => emit(file.path, file.text)))
  await emit(resolve(outdir, 'index.html'), await readFile('index.html', 'utf8').then(t => t.replaceAll('\r\n','\n')))
}
if (process.argv.includes('--watch')) {
  const ctx = await context({ ...options, plugins: [{name: 'emit', setup(b) { b.onEnd(publish) }}] })
  await ctx.watch()
} else await publish(await build(options))
