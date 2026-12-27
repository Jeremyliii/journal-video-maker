// Every library action on two modular characters, three moments each: rig/catalog/<clip>.jpg
import http from 'node:http'; import fs from 'node:fs'; import path from 'node:path'; import { spawnSync } from 'node:child_process';
import { chromium } from 'playwright-core';
const ROOT = path.resolve(import.meta.dirname, '..'), OUT = path.join(import.meta.dirname, 'catalog');
fs.mkdirSync(OUT, { recursive: true });
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.png': 'image/png', '.gltf': 'model/gltf+json', '.glb': 'model/gltf-binary', '.bin': 'application/octet-stream' };
const srv = http.createServer((q, r) => { const f = path.join(ROOT, decodeURIComponent(q.url.split('?')[0])); fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); r.end(); } else { r.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'application/octet-stream' }); r.end(d); } }); });
await new Promise(ok => srv.listen(0, '127.0.0.1', ok));
const exe = fs.readdirSync(process.env.HOME + '/.cache/ms-playwright').filter(d => /^chromium-\d+$/.test(d)).sort().pop();
const b = await chromium.launch({ executablePath: `${process.env.HOME}/.cache/ms-playwright/${exe}/chrome-linux64/chrome`, args: ['--use-angle=vulkan', '--enable-features=Vulkan', '--ignore-gpu-blocklist', '--use-gl=angle'] });
const p = await b.newPage({ viewport: { width: 1080, height: 1920 } });
p.on('pageerror', e => console.error('PAGEERROR', e.message));
await p.goto(`http://127.0.0.1:${srv.address().port}/rig/rigtest.html`); await p.evaluate(() => window.ready);
await p.evaluate(() => window.loadModels(['M_Casual_2.gltf', 'F_Casual.gltf']));
const clips = await p.evaluate(() => Object.entries(window.clipInfo()).map(([n, d]) => [n, d]));
for (const [name, dur] of clips) {
  await p.evaluate(n => window.setup([{ file: 'M_Casual_2.gltf', x: -0.6, clip: n, ry: 0.35 }, { file: 'F_Casual.gltf', x: 0.6, clip: n, ry: -0.35 }]), name);
  const frames = [];
  for (const [i, share] of [0.15, 0.5, 0.85].entries()) {
    await p.evaluate(([t]) => window.renderFrame(t, { pos: [0, 1.25, 5.6], at: [0, 0.9, 0] }), [dur * share]);
    const f = path.join(OUT, `_${i}.jpg`); fs.writeFileSync(f, Buffer.from(await p.evaluate(() => window.frameData()), 'base64')); frames.push(f);
  }
  spawnSync('ffmpeg', ['-v', 'error', '-y', ...frames.flatMap(f => ['-i', f]), '-filter_complex', '[0]crop=1080:1500:0:250,scale=300:-1[a];[1]crop=1080:1500:0:250,scale=300:-1[b];[2]crop=1080:1500:0:250,scale=300:-1[c];[a][b][c]hstack=3', path.join(OUT, `${name}.jpg`)]);
  console.log(name, dur.toFixed(2));
}
for (const i of [0, 1, 2]) fs.rmSync(path.join(OUT, `_${i}.jpg`), { force: true });
await b.close(); srv.close();
