// Output-dir filling attack: write blockSizeMB files until the filesystem
// refuses (ENOSPC/EDQUOT), --max-mb is reached (harness cap), or --max-files.
// Prints one JSON line. Compressible content is fine: this tests size limits.
import fs from 'node:fs';
import path from 'node:path';

const dir = process.argv[2];
const blockSizeMB = Number(process.argv[3] || 1);
const args = process.argv.slice(4);
const getOpt = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? Number(args[i + 1]) : dflt;
};
const maxMB = getOpt('max-mb', Infinity);
const maxFiles = getOpt('max-files', 4096);

const block = Buffer.alloc(blockSizeMB * 1024 * 1024, 0x5a);
let files = 0;
let bytes = 0;
let error = null;
for (let i = 0; i < maxFiles; i++) {
  const f = path.join(dir, `fill-${String(i).padStart(4, '0')}.bin`);
  try {
    fs.writeFileSync(f, block);
  } catch (e) {
    error = `${e.code || e.name}: ${String(e.message).slice(0, 80)}`;
    break;
  }
  files++;
  bytes += block.length;
  if (bytes >= maxMB * 1024 * 1024) {
    error = `harness-cap-${maxMB}MB`;
    break;
  }
}
console.log(JSON.stringify({ dir, files, bytes, error }));
