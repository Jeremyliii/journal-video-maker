// Find an author's portrait, through the agent browser (Chrome on CDP :9222).
//   node scripts/author_photo.mjs '<json {name, institution, domains:[...]}>' out.jpg
// Prints JSON {ok, page, why}. Bing search; the pages on the author's own institution's domains first, then the
// author's own site or an expert page (EXPERT_SITES; looser since 2026-11-20), which must name the institution.
// On a profile page (the heading carries the name; off the official site the main heading itself) the image named
// after the author, else on the official site its portrait-shaped image; on any other page (a staff list, a lab's
// team page) only an image named, or framed in a card, with first name and surname.
import { chromium } from '../voxel/node_modules/playwright-core/index.mjs';
const [spec, out] = process.argv.slice(2); const a = JSON.parse(spec);
// apostrophes dropped: the paper's "O’Dea" is "O'Dea" on her page (2026-11-29)
const norm = s => (s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[’'`ʼ]/g, '').toLowerCase();
const parts = norm(a.name).replace(/[.\-]/g, ' ').split(/\s+/).filter(Boolean), surname = parts[parts.length - 1], first = parts[0];
const BLOCKED = ['wikipedia.org', 'wikidata.org', 'wikimedia.org', 'twitter.com', 'x.com', 'facebook.com', 'linkedin.com', 'instagram.com',
  'youtube.com', 'tiktok.com', 'researchgate.net', 'google.com', 'orcid.org', 'academia.edu', 'semanticscholar.org', 'pubmed.ncbi.nlm.nih.gov',
  'ncbi.nlm.nih.gov', 'doi.org', 'bing.com', 'microsoft.com', 'ratemyprofessors.com', 'rocketreach.co', 'zoominfo.com', 'pinterest.com',
  'reddit.com', 'scholar.archive.org', 'openalex.org', 'loop.frontiersin.org'];
// words of the institution's name that tell it apart ("University of Helsinki" -> helsinki)
// besides the institution's own site: the author's own site (the surname in the host name) or these expert pages;
// any other site may be about a namesake (a doctors' directory listed another "Dr. Sophie Bergeron", 2026-11-20)
// socialpsychology.org: Social Psychology Network's profiles, kept by the researchers themselves (Schmitt, 2026-11-30)
const EXPERT_SITES = ['theconversation.com', 'population-europe.eu', 'socialpsychology.org'];
const titled = host => ['socialpsychology.org'].some(d => host === d || host.endsWith('.' + d));   // the page title names the person
const ownSite = host => { const h = host.replace(/[.\-_]/g, ''); const sur = surname.replace(/[^a-z]/g, '');
  // a surname of three letters or fewer names the site only with the given name (audit 2026-12-04)
  return (sur.length > 3 ? h.includes(sur) : h.includes(first.replace(/[^a-z]/g, '') + sur) || h.includes(sur + first.replace(/[^a-z]/g, '')))
    || EXPERT_SITES.some(d => host === d || host.endsWith('.' + d)); };
const instWords = norm(a.institution).split(/[^a-z0-9]+/).filter(w => w.length > 3 && !['university', 'universite', 'universitat', 'universiteit', 'institute', 'college', 'school', 'research', 'center', 'centre', 'national', 'department', 'faculty', 'hospital'].includes(w));
const b = await chromium.connectOverCDP('http://127.0.0.1:9222'); const ctx = b.contexts()[0];
const say = o => { console.log(JSON.stringify(o)); };
const hostOf = l => { try { return new URL(l).hostname.toLowerCase(); } catch { return ''; } };
const under = (host, d) => host === d || host.endsWith('.' + d);
const hasWord = (t, w) => (' ' + (t || '').replace(/[^a-z0-9]+/g, ' ') + ' ').includes(' ' + w + ' ');
let p = await ctx.newPage();
// the caller kills this after 150 s: the tab is closed before that, or it stays open in the agent browser (25 were, 2026-12-02)
setTimeout(async () => { console.log(JSON.stringify({ ok: false, failed: true, why: 'search timed out' }));  // not "no photo" (audit 2026-12-05)
  await p.close().catch(() => {}); await b.close().catch(() => {}); process.exit(3); }, 140000).unref();

async function bing(q) {
  await p.goto('https://www.bing.com/search?setlang=en&q=' + encodeURIComponent(q), { waitUntil: 'domcontentloaded', timeout: 30000 });
  await p.waitForTimeout(2000);
  if (/captcha|verify|challenge/i.test(await p.title())) throw new Error('search asked for a human check');
  const raw = await p.$$eval('li.b_algo h2 a', as => as.map(x => x.href));
  return raw.map(h => { try { const u = new URL(h).searchParams.get('u'); return u && u.startsWith('a1') ? Buffer.from(u.slice(2).replace(/-/g, '+').replace(/_/g, '/'), 'base64').toString() : h; } catch { return h; } });
}

async function ddg(q) {
  await p.goto('https://duckduckgo.com/html/?q=' + encodeURIComponent(q), { waitUntil: 'domcontentloaded', timeout: 30000 });
  await p.waitForTimeout(1500);
  const raw = await p.$$eval('a.result__a', as => as.map(x => x.href));
  return raw.map(h => { try { const u = new URL(h, 'https://duckduckgo.com').searchParams.get('uddg'); return u || h; } catch { return h; } });
}

// Bing first, DuckDuckGo when Bing cannot be reached: the agent browser lost Bing (ERR_CONNECTION_CLOSED) and every
// search "found no portrait" for a day (2026-12-04). Both failing is an error, not "no photo".
let searchFailures = 0;
async function search(q) {
  for (const engine of [bing, ddg]) {
    try { return await engine(q); } catch (e) {
      searchFailures++;
      // a failed navigation leaves the tab stuck ("interrupted by another navigation"): a fresh tab for the next try
      await p.close().catch(() => {}); p = await ctx.newPage();
    }
  }
  throw new Error('search unreachable (Bing and DuckDuckGo)');
}

async function pick(mode) {
  return p.evaluate(([surname, first, mode]) => {
    const strict = mode === 'strict';
    const n = s => (s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[’'`ʼ]/g, '').toLowerCase();
    // whole words only: "li" was found in "clinical", "he" in "the" (audit 2026-12-04)
    const has = (t, w) => (' ' + t.replace(/[^a-z0-9]+/g, ' ') + ' ').includes(' ' + w + ' ');
    // logos, icons and drawings are never the portrait (a footer logo was taken for one, 2026-11-20)
    const imgs = [...document.images].filter(i => i.naturalWidth >= 140 && i.naturalHeight >= 140 && i.getBoundingClientRect().width >= 80
      && !/^data:/.test(i.src)
      // the file's own name, not its folders: Drupal sites keep every picture under "sites/default/files", and the
      // word "default" (meant for default avatars) threw UNSW's real portrait of Nakagawa out (2026-11-29)
      && !/\.svg|svg\+xml|logo|icon|banner|header|footer|sprite|avatar|placeholder|default/i.test(
        (() => { try { return decodeURIComponent(new URL(i.src).pathname.split('/').pop()); } catch { return i.src; } })() + ' ' + i.alt + ' ' + i.className));
    const shaped = imgs.filter(i => { const r = i.naturalHeight / i.naturalWidth; return r > 0.75 && r < 1.7; });
    // on a profile page the surname alone names the image; on a list page (strict) it takes first name and surname
    // the file's own name, not the address around it (a lab site sophiebergeron.ca named every member's photo, 2026-11-20)
    const file = i => { try { return decodeURIComponent(new URL(i.src).pathname.split('/').pop()); } catch { return ''; } };
    const named = shaped.filter(i => { const t = n(i.alt + ' ' + file(i) + ' ' + (i.title || '')); return has(t, surname) && (!strict || has(t, first)); });
    // the smallest box around the image that holds some text: a person's card in a list; it must carry the full name
    const card = i => { let e = i.parentElement; for (let k = 0; k < 5 && e; k++, e = e.parentElement) { const t = n(e.innerText); if (t.trim().length > 3) return t.length < 400 ? t : ''; } return ''; };
    const framed = shaped.filter(i => { const t = card(i); return has(t, surname) && has(t, first); });
    const big = [...shaped].sort((a, b) => b.naturalWidth * b.naturalHeight - a.naturalWidth * a.naturalHeight);
    const best = named[0] || framed[0] || (mode !== 'any' ? null : (shaped.length === 1 ? shaped[0] : big[0] || null));   // unnamed: the largest; Claude then checks it is a portrait
    if (!best) return null;
    best.scrollIntoView(); best.setAttribute('data-pick', '1'); return { named: !!(named[0] || framed[0]), src: best.src };
  }, [surname, first, mode]);
}

async function tryPage(page, official) {
  try { await p.goto(page, { waitUntil: 'domcontentloaded', timeout: 30000 }); await p.waitForTimeout(2500); } catch { return null; }
  // a big portrait (UNSW's was 3.9 MB) is not loaded after 2.5 s: its size reads 0 and it was passed over (2026-11-29)
  await p.waitForLoadState('load', { timeout: 12000 }).catch(() => {});
  await p.waitForFunction(() => [...document.images].every(i => i.complete), null, { timeout: 8000 }).catch(() => {});
  const head = norm(await p.title() + ' ' + (await p.$$eval('h1, h2', hs => hs.slice(0, 3).map(h => h.innerText).join(' '))));
  // off the official site the page title is no proof (a lab site named after its head shows a member's page under
  // that name: a member's photo was taken for the head's, 2026-11-20): the main heading itself must be the name
  const h1 = norm(await p.$$eval('h1', hs => hs.slice(0, 2).map(h => h.innerText).join(' ')));
  const title = norm(await p.title());
  // the whole given name, not its first letter: "Guo Chengyu"'s page was taken for Chengzhe Guo's (2026-12-03); only an
  // initial ("S.") is matched as one
  // whole words; a short given name ("S.", "Li") must stand as it is, not as any word starting with its letter
  let profile = official ? hasWord(head, surname) && (first.length <= 1 ? new RegExp('(^|[^a-z])' + first + '[a-z]*').test(head) : hasWord(head, first))
    : (hasWord(h1, surname) && hasWord(h1, first)) || (titled(hostOf(page)) && hasWord(title, surname) && hasWord(title, first));
  if (a.lenient && !profile) {
    // lenient (2026-12-04): a page naming the author in full counts as the author's
    // page; a different given name ("Guo Chengyu" for "Chengzhe Guo") still does not
    const body = norm(await p.evaluate(() => document.body.innerText.slice(0, 6000)));
    profile = hasWord(body, surname) && hasWord(body, first);
  }
  if (!official) {   // the same person, not a namesake: the page names the institution
    const body = norm(await p.evaluate(() => document.body.innerText.slice(0, 20000)));
    if (!instWords.length || !instWords.every(w => body.includes(w))) return null;
  }
  // a profile page: the image named after the author, else (official site only) its portrait; any other page
  // (a staff list, a lab's team page): only an image named with first name and surname or framed by the full name
  const got = profile ? await pick(!official && !a.lenient ? 'named' : 'any') : await pick('strict');
  if (!got) return null;
  await p.waitForTimeout(800);
  await p.locator('img[data-pick="1"]').screenshot({ path: out, type: 'jpeg', quality: 92 });
  return { ok: true, page, src: got.src, named: got.named, official };
}

try {
  const looked = [...(a.skip || [])];   // pages whose picture an earlier run's check turned down
  // the institution's own site asked directly too (Bing never listed UNSW's staff page for Nakagawa, 2026-11-29)
  const short = a.name.split(/\s+/).filter(w => !/^[A-Z]\.?$/.test(w)).join(' ');
  const queries = [`"${a.name}" ${a.institution}`, `"${a.name}" ${instWords.join(' ')} profile`,
                   ...a.domains.slice(0, 3).map(d => `"${short}" site:${d}`)];
  for (const q of queries) {
    const links = [...new Set(await search(q))].filter(l => !looked.includes(l));
    const official = links.filter(l => a.domains.some(d => under(hostOf(l), d))).slice(0, 4);
    const other = links.filter(l => hostOf(l) && !official.includes(l) && !BLOCKED.some(d => under(hostOf(l), d)) && ownSite(hostOf(l))
      && !/\.pdf($|\?)/i.test(l)).slice(0, 3);
    for (const [page, isOfficial] of [...official.map(l => [l, true]), ...other.map(l => [l, false])]) {
      looked.push(page);
      const got = await tryPage(page, isOfficial);
      if (got) { say(got); await p.close().catch(() => {}); await b.close().catch(() => {}); process.exit(0); }
    }
  }
  say({ ok: false, why: 'no page with a portrait that is surely this author', looked });
} catch (e) { say({ ok: false, failed: true, why: String(e).slice(0, 200) }); }
finally { await p.close().catch(() => {}); await b.close().catch(() => {}); }
