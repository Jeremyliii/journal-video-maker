// Screenshot of an HTML file's #c element:  node scripts/html_shot.mjs page.html out.jpg [width height]
import { chromium } from '../voxel/node_modules/playwright-core/index.mjs';
import fs from 'node:fs';
const [page, out, w = '1080', h = '1920'] = process.argv.slice(2);
const exe = fs.readdirSync(process.env.HOME + '/.cache/ms-playwright').filter(d => /^chromium-\d+$/.test(d)).sort().pop();
const b = await chromium.launch({ executablePath: `${process.env.HOME}/.cache/ms-playwright/${exe}/chrome-linux64/chrome` });
const p = await b.newPage({ viewport: { width: +w, height: +h } });
await p.goto('file://' + fs.realpathSync(page)); await p.evaluate(() => document.fonts.ready); await p.waitForTimeout(300);
await p.locator('#c').screenshot({ path: out, type: out.endsWith('.png') ? 'png' : 'jpeg', quality: out.endsWith('.png') ? undefined : 92 });
await b.close();
