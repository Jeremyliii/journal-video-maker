// node rig/hshot.mjs spec.json outprefix   (spec: {people:[{file,x,clip,ry}], cam, times})
import http from 'node:http'; import fs from 'node:fs'; import path from 'node:path';
import { chromium } from 'playwright-core';
const ROOT = path.resolve(import.meta.dirname, '..'), [specFile, out] = process.argv.slice(2);
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.png': 'image/png', '.gltf': 'model/gltf+json', '.glb': 'model/gltf-binary', '.bin': 'application/octet-stream' };
const srv = http.createServer((q, r) => { const f = path.join(ROOT, decodeURIComponent(q.url.split('?')[0])); fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); r.end(); } else { r.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'application/octet-stream' }); r.end(d); } }); });
await new Promise(ok => srv.listen(0, '127.0.0.1', ok));
const exe = fs.readdirSync(process.env.HOME + '/.cache/ms-playwright').filter(d => /^chromium-\d+$/.test(d)).sort().pop();
const b = await chromium.launch({ executablePath: `${process.env.HOME}/.cache/ms-playwright/${exe}/chrome-linux64/chrome`, args: ['--use-angle=vulkan', '--enable-features=Vulkan', '--ignore-gpu-blocklist', '--use-gl=angle'] });
const p = await b.newPage({ viewport: { width: 1080, height: 1920 } });
p.on('pageerror', e => console.error('PAGEERROR', e.message)); p.on('console', m => { if (m.type() === 'error' && !/404/.test(m.text())) console.error(m.text().slice(0, 300)); });
await p.goto(`http://127.0.0.1:${srv.address().port}/rig/ext/htest.html`); await p.waitForFunction(() => window.out === 'ready');
const spec = JSON.parse(fs.readFileSync(specFile, 'utf8'));
for (const [k, shot] of (spec.shots || [spec]).entries()) {
  await p.evaluate(l => window.setup(l), shot.people);
  if (shot.source != null) await p.evaluate(([x, c]) => window.showSource(x, c), [shot.source, shot.sourceClip]);
  for (const [i, t] of shot.times.entries()) { await p.evaluate(([t, c]) => window.renderFrame(t, c), [t, shot.cam]); fs.writeFileSync(`${out}${shot.name || k}_${i}.jpg`, Buffer.from(await p.evaluate(() => window.frameData()), 'base64')); }
}
await b.close(); srv.close();
