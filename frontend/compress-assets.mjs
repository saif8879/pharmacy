import { readdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { brotliCompressSync, constants } from 'node:zlib'

const output = 'dist/assets'
for (const filename of await readdir(output)) {
  if (!/\.(css|js)$/.test(filename)) continue
  const path = join(output, filename)
  const compressed = brotliCompressSync(await readFile(path), {
    params: { [constants.BROTLI_PARAM_QUALITY]: 6 },
  })
  await writeFile(path + '.br', compressed)
}
