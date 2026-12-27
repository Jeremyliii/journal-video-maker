// Draws block-figure shots (stage.js) into video clips.
//   node render.mjs shots.json out_dir            one <id>.mp4 per shot, 30 fps, as long as its "dur"
//   node render.mjs shots.json out_dir --stills   one <id>.jpg per shot (its middle), for a quick look
//   node render.mjs --catalog                      the stages (with their spots), figures and emotes, as JSON
import http from 'node:http'; import fs from 'node:fs'; import path from 'node:path'; import { spawn } from 'node:child_process';
import { chromium } from 'playwright-core';
const ROOT = import.meta.dirname, [specFile, outDir, flag] = process.argv.slice(2), FPS = 30;
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.png': 'image/png', '.jpg': 'image/jpeg', '.gltf': 'model/gltf+json', '.glb': 'model/gltf-binary', '.bin': 'application/octet-stream', '.fbx': 'application/octet-stream' };
const srv = http.createServer((q, r) => { const f = path.join(ROOT, decodeURIComponent(q.url.split('?')[0])); fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); r.end(); } else { r.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'application/octet-stream' }); r.end(d); } }); });
await new Promise(ok => srv.listen(0, '127.0.0.1', ok));
const exe = fs.readdirSync(process.env.HOME + '/.cache/ms-playwright').filter(d => /^chromium-\d+$/.test(d)).sort().pop();
const b = await chromium.launch({ executablePath: `${process.env.HOME}/.cache/ms-playwright/${exe}/chrome-linux64/chrome`, headless: true, args: ['--use-angle=vulkan', '--enable-features=Vulkan', '--ignore-gpu-blocklist', '--use-gl=angle'] });
const p = await b.newPage({ viewport: { width: 1080, height: 1920 } });
let failed = '';
p.on('pageerror', e => { failed = e.message; console.error('PAGEERROR', e.message); });
p.on('console', m => { if (m.type() === 'error') console.error(m.text().slice(0, 400)); });
await p.goto(`http://127.0.0.1:${srv.address().port}/stage.html`); await p.evaluate(() => window.ready);
const frame = async t => { await p.evaluate(t => window.renderFrame(t), t); return Buffer.from(await p.evaluate(() => window.frameData()), 'base64'); };
if (specFile === '--catalog') console.log(JSON.stringify(await p.evaluate(() => window.catalog())));
else {
  fs.mkdirSync(outDir, { recursive: true });
  for (const shot of JSON.parse(fs.readFileSync(specFile, 'utf8'))) {
    await p.evaluate(s => window.loadShot(s), shot);
    // measured checks (stage.js checkFrame) at five moments: what goes wrong, and when
    const checks = [];
    for (const share of [.1, .3, .5, .7, .9]) for (const p_ of await p.evaluate(t => window.checkFrame(t), (shot.dur || 4) * share)) checks.push(`${Math.round(share * 100)}%: ${p_}`);
    fs.writeFileSync(path.join(outDir, `${shot.id}.check.json`), JSON.stringify(checks));
    if (flag === '--stills') { fs.writeFileSync(path.join(outDir, `${shot.id}.jpg`), await frame((shot.dur || 4) * (shot.still ?? .6))); continue; }
    const out = path.join(outDir, `${shot.id}.mp4`), n = Math.max(1, Math.round((shot.dur || 4) * FPS));
    const ff = spawn('ffmpeg', ['-y', '-v', 'error', '-f', 'image2pipe', '-c:v', 'mjpeg', '-r', String(FPS), '-i', '-', '-c:v', 'libx264', '-crf', '17', '-preset', 'medium', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', out], { stdio: ['pipe', 'inherit', 'inherit'] });
    for (let i = 0; i < n; i++) { const buf = await frame(i / FPS); if (!ff.stdin.write(buf)) await new Promise(ok => ff.stdin.once('drain', ok)); }
    ff.stdin.end(); await new Promise(ok => ff.on('close', ok));
    if (failed) break;
  }
}
await b.close(); srv.close(); process.exit(failed ? 1 : 0);
