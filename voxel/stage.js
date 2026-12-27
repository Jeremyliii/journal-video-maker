// Block-figure 3D shots for the explainer videos. A shot is plain data (stage, cast, actions, camera): the
// pipeline writes it, this page draws it. Every frame is a pure function of (shot, t), so a render is exact
// and repeatable. window.loadShot(spec) builds the scene, window.renderFrame(t) draws second t of it.
import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import * as People from '/rig/people.js';

const W = 1080, H = 1920;
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setSize(W, H); renderer.setPixelRatio(1);
renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
document.body.appendChild(renderer.domElement);

const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const smooth = (a, b, x) => { const u = clamp((x - a) / (b - a || 1e-6)); return u * u * (3 - 2 * u); };
const lerp = (a, b, u) => a + (b - a) * u;
const rad = d => d * Math.PI / 180;
const C = hex => new THREE.Color(hex);
function hash(s) { let h = 2166136261; for (const ch of String(s)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619); return (h >>> 0) / 4294967296; }

// ---------------------------------------------------------------- materials and blocks
const mats = new Map();
function mat(color, opts = {}) {
  const key = color + JSON.stringify(opts);
  if (!mats.has(key)) mats.set(key, new THREE.MeshStandardMaterial({ color: C(color), roughness: .85, metalness: 0, ...opts }));
  return mats.get(key);
}
function box(w, h, d, color, r = .06, opts) {
  const m = new THREE.Mesh(new RoundedBoxGeometry(w, h, d, 3, Math.min(r, w / 2.2, h / 2.2, d / 2.2)), mat(color, opts));
  m.castShadow = true; m.receiveShadow = true; return m;
}
function at(obj, x, y, z) { obj.position.set(x, y, z); return obj; }
function group(...kids) { const g = new THREE.Group(); kids.forEach(k => g.add(k)); return g; }

// ---------------------------------------------------------------- faces and emotes (drawn on canvases)
function faceTexture(look, skin) {
  const c = document.createElement('canvas'); c.width = c.height = 128; const g = c.getContext('2d');
  g.fillStyle = skin; g.fillRect(0, 0, 128, 128);
  g.fillStyle = '#2b2118'; g.strokeStyle = '#2b2118'; g.lineWidth = 7; g.lineCap = 'round';
  const eye = (x, kind) => {
    if (kind === 'open') { g.fillRect(x - 10, 46, 20, 28); g.fillStyle = '#fff'; g.fillRect(x - 6, 50, 8, 8); g.fillStyle = '#2b2118'; }
    else if (kind === 'wide') { g.fillRect(x - 10, 44, 20, 28); g.fillStyle = '#fff'; g.fillRect(x - 4, 48, 8, 8); g.fillStyle = '#2b2118'; }
    else if (kind === 'smile') { g.beginPath(); g.arc(x, 66, 11, Math.PI * 1.1, Math.PI * 1.9); g.stroke(); }
    else if (kind === 'closed') { g.beginPath(); g.moveTo(x - 11, 62); g.lineTo(x + 11, 62); g.stroke(); }
    else if (kind === 'down') { g.beginPath(); g.arc(x, 56, 11, Math.PI * .1, Math.PI * .9); g.stroke(); }
    else if (kind === 'angry') { g.fillRect(x - 8, 56, 16, 16); g.beginPath(); g.moveTo(x - 14 * Math.sign(x - 64), 42); g.lineTo(x + 12 * Math.sign(x - 64), 52); g.stroke(); }
  };
  const eyes = { neutral: 'open', happy: 'smile', sad: 'down', angry: 'angry', sleep: 'closed', surprised: 'wide', cry: 'down', calm: 'closed' }[look] || 'open';
  eye(40, eyes); eye(88, eyes);
  g.lineWidth = 6;
  if (look === 'happy') { g.beginPath(); g.arc(64, 84, 13, Math.PI * .1, Math.PI * .9); g.stroke(); }
  else if (look === 'sad' || look === 'cry') { g.beginPath(); g.arc(64, 104, 12, Math.PI * 1.15, Math.PI * 1.85); g.stroke(); }
  else if (look === 'angry') { g.beginPath(); g.moveTo(52, 96); g.lineTo(76, 96); g.stroke(); }
  else if (look === 'surprised') { g.beginPath(); g.arc(64, 96, 8, 0, Math.PI * 2); g.fill(); }
  else if (look === 'sleep' || look === 'calm') { g.beginPath(); g.moveTo(58, 94); g.lineTo(70, 94); g.stroke(); }
  else { g.beginPath(); g.arc(64, 88, 9, Math.PI * .15, Math.PI * .85); g.stroke(); }
  g.fillStyle = 'rgba(255,120,120,.38)'; g.beginPath(); g.arc(22, 86, 10, 0, 7); g.arc(106, 86, 10, 0, 7); g.fill();
  if (look === 'cry') { g.fillStyle = '#6ec6ff'; g.fillRect(36, 70, 8, 26); g.fillRect(84, 70, 8, 26); }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.magFilter = THREE.NearestFilter; return t;
}
const EMOTES = { heart: '❤️', broken_heart: '💔', zzz: '💤', question: '❓', exclaim: '❗', anger: '💢', tear: '💧', sparkle: '✨', sweat: '💦',
  music: '🎵', bulb: '💡', check: '✅', cross: '❌', star: '⭐', fire: '🔥', money: '💰', clock: '⏰', pill: '💊', brain: '🧠', chat: '💬', thumbs: '👍' };
function emojiSprite(char, size = 1) {
  const c = document.createElement('canvas'); c.width = c.height = 160; const g = c.getContext('2d');
  g.font = '120px "Noto Color Emoji", sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(char, 80, 88);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace;
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: t, transparent: true, depthTest: false })); s.scale.setScalar(size); s.renderOrder = 10; return s;
}

// ---------------------------------------------------------------- figures
const SKIN = ['#f6d1b0', '#eec19a', '#f9dcc4', '#e3ae86'];
const KINDS = {
  man: { h: 1, top: '#5b8def', bottom: '#3b4a6b', hair: '#3a2a20', style: 'short' },
  woman: { h: .96, top: '#f48fb1', bottom: '#7a5c8e', hair: '#5a3825', style: 'long' },
  boy: { h: .68, top: '#4fc3a1', bottom: '#44608a', hair: '#2e2018', style: 'short' },
  girl: { h: .66, top: '#ffd166', bottom: '#ef8fa0', hair: '#4a2f20', style: 'tails' },
  grandpa: { h: .94, top: '#9aa7b8', bottom: '#5d6470', hair: '#e6e6e6', style: 'bald' },
  grandma: { h: .9, top: '#c9a2d6', bottom: '#6f6680', hair: '#ececec', style: 'bun' },
  baby: { h: .42, top: '#ffe0a3', bottom: '#ffe0a3', hair: '#6b4a35', style: 'tuft' },
  doctor: { h: 1, top: '#ffffff', bottom: '#4a5a78', hair: '#3a2a20', style: 'short' },
  student: { h: .9, top: '#7cc6fe', bottom: '#3d4f7c', hair: '#33241b', style: 'short' },
};
function makePerson(kind, id, outfit = {}) {
  const k = { ...(KINDS[kind] || KINDS.man), ...outfit }, s = k.h, skin = SKIN[Math.floor(hash(id + kind) * SKIN.length)];
  const root = new THREE.Group(), body = new THREE.Group(); root.add(body);
  const legL = group(at(box(.2 * s, .5 * s, .22 * s, k.bottom), 0, -.25 * s, 0)), legR = group(at(box(.2 * s, .5 * s, .22 * s, k.bottom), 0, -.25 * s, 0));
  at(legL, -.13 * s, .5 * s, 0); at(legR, .13 * s, .5 * s, 0);
  const torso = at(box(.52 * s, .56 * s, .32 * s, k.top), 0, .78 * s, 0);
  const armL = group(at(box(.16 * s, .46 * s, .19 * s, k.top), 0, -.2 * s, 0), at(box(.17 * s, .17 * s, .2 * s, skin, .05), 0, -.5 * s, 0));
  const armR = armL.clone(true); at(armL, -.345 * s, 1.02 * s, 0); at(armR, .345 * s, 1.02 * s, 0);
  const hs = kind === 'baby' ? .46 : .62 * (s < .8 ? 1.12 : 1);
  const head = new THREE.Group(); at(head, 0, 1.06 * s + hs * s / 2 + .02, 0);
  const skull = box(hs * s, hs * s, hs * s * .92, skin, .08); head.add(skull);
  const face = new THREE.Mesh(new THREE.PlaneGeometry(hs * s * .96, hs * s * .96), new THREE.MeshBasicMaterial({ transparent: true }));
  at(face, 0, 0, hs * s * .46 + .003); head.add(face);
  const hw = hs * s;
  if (k.style !== 'bald') head.add(at(box(hw * 1.06, hw * .34, hw * 1.0, k.hair, .06), 0, hw * .4, -.01));
  if (k.style === 'bald') { head.add(at(box(hw * 1.06, hw * .3, hw * .3, k.hair, .05), 0, hw * .1, -hw * .36)); }
  if (k.style === 'long') { head.add(at(box(hw * 1.08, hw * .95, hw * .28, k.hair, .06), 0, -hw * .08, -hw * .4)); head.add(at(box(hw * .16, hw * .7, hw * .5, k.hair, .05), -hw * .5, -.02, -hw * .1)); head.add(at(box(hw * .16, hw * .7, hw * .5, k.hair, .05), hw * .5, -.02, -hw * .1)); }
  if (k.style === 'short' || k.style === 'tuft') head.add(at(box(hw * 1.06, hw * .5, hw * .3, k.hair, .06), 0, hw * .18, -hw * .38));
  if (k.style === 'bun') { head.add(at(box(hw * .4, hw * .34, hw * .4, k.hair, .1), 0, hw * .66, -hw * .1)); head.add(at(box(hw * 1.06, hw * .5, hw * .3, k.hair, .06), 0, hw * .18, -hw * .38)); }
  if (k.style === 'tails') { head.add(at(box(hw * .26, hw * .5, hw * .26, k.hair, .08), -hw * .62, -hw * .05, -hw * .1)); head.add(at(box(hw * .26, hw * .5, hw * .26, k.hair, .08), hw * .62, -hw * .05, -hw * .1)); head.add(at(box(hw * 1.06, hw * .5, hw * .3, k.hair, .06), 0, hw * .18, -hw * .38)); }
  if (kind === 'grandpa' || kind === 'grandma' || kind === 'doctor') { // glasses: frames only, the eyes stay clear
    const rim = '#3b3b3b', z = hw * .47, w = hw * .32, h = hw * .26, th = hw * .035;
    for (const x of [-hw * .23, hw * .23]) head.add(at(box(w, th, .02, rim, .008), x, hw * .05 + h / 2, z), at(box(w, th, .02, rim, .008), x, hw * .05 - h / 2, z),
      at(box(th, h, .02, rim, .008), x - w / 2, hw * .05, z), at(box(th, h, .02, rim, .008), x + w / 2, hw * .05, z));
    head.add(at(box(hw * .14, th, .02, rim, .008), 0, hw * .05, z));
  }
  body.add(legL, legR, torso, armL, armR, head);
  const emote = new THREE.Group(), emoteY = 1.06 * s + hs * s + .34; at(emote, 0, emoteY, 0); root.add(emote);
  const hold = new THREE.Group(); at(hold, 0, -.5 * s, .14 * s); armR.add(hold);
  const faces = {}; const look = name => { faces[name] ||= faceTexture(name, skin); if (face.material.map !== faces[name]) { face.material.map = faces[name]; face.material.needsUpdate = true; } };
  look('neutral');
  return { root, body, legL, legR, armL, armR, head, emote, emoteY, hold, look, s, kind, face, height: (1.06 + hs + .1) * s };
}
function petFace(cat, fur, dark) {   // a cat or dog face: eyes, a nose, a small mouth (and whiskers on a cat)
  const c = document.createElement('canvas'); c.width = c.height = 128; const g = c.getContext('2d');
  g.fillStyle = fur; g.fillRect(0, 0, 128, 128);
  if (!cat) { g.fillStyle = 'rgba(255,255,255,.35)'; g.fillRect(36, 70, 56, 58); }
  return look => {
    const k = document.createElement('canvas'); k.width = k.height = 128; const h = k.getContext('2d'); h.drawImage(c, 0, 0);
    const ink = dark ? '#f5d76e' : '#2b2118';   // on black fur the eyes are drawn light (amber), or they vanish
    h.fillStyle = ink; h.strokeStyle = ink; h.lineWidth = 6; h.lineCap = 'round';
    const shut = look === 'sleep' || look === 'calm', happy = look === 'happy';
    for (const x of [38, 90]) {
      if (shut) { h.beginPath(); h.moveTo(x - 11, 54); h.lineTo(x + 11, 54); h.stroke(); }
      else if (happy) { h.beginPath(); h.arc(x, 58, 10, Math.PI * 1.1, Math.PI * 1.9); h.stroke(); }
      else { h.fillRect(x - 9, 42, 18, 24); if (dark) { h.fillStyle = '#1a1410'; h.fillRect(x - 3, 44, 6, 20); } h.fillStyle = '#fff'; h.fillRect(x - 5, 46, 7, 7); h.fillStyle = ink; }
    }
    h.fillStyle = cat ? '#f28a9a' : '#2b2118'; h.strokeStyle = dark ? '#d9c9b8' : '#2b2118'; h.beginPath(); h.moveTo(56, 74); h.lineTo(72, 74); h.lineTo(64, 84); h.fill();
    h.lineWidth = 4; h.beginPath(); h.arc(57, 86, 7, 0, Math.PI * .9); h.arc(71, 86, 7, Math.PI * .1, Math.PI); h.stroke();
    if (cat) { h.strokeStyle = dark ? 'rgba(240,235,225,.8)' : 'rgba(40,30,25,.7)'; h.lineWidth = 3;
      for (const [y, d] of [[78, -4], [86, 2]]) { h.beginPath(); h.moveTo(30, y); h.lineTo(4, y + d); h.moveTo(98, y); h.lineTo(124, y + d); h.stroke(); } }
    h.fillStyle = 'rgba(255,120,120,.35)'; h.beginPath(); h.arc(22, 76, 9, 0, 7); h.arc(106, 76, 9, 0, 7); h.fill();
    const t = new THREE.CanvasTexture(k); t.colorSpace = THREE.SRGBColorSpace; t.magFilter = THREE.NearestFilter; return t;
  };
}
function makePet(kind, id) {
  const cat = kind === 'cat', pick = hash(id);
  // cats: orange tabby, grey, black-and-white, cream; dogs: golden, brown, black-and-tan, white
  const coats = cat ? [['#f0a34e', '#c9752a'], ['#9aa0a8', '#6f757d'], ['#2f2f33', '#f2f2f2'], ['#f3dfbf', '#e2c49a']]
                    : [['#e1b06a', '#b8843f'], ['#9b6a43', '#6e4a2c'], ['#2c2522', '#b8763c'], ['#f4efe6', '#d9cfc0']];
  const [col, alt] = coats[Math.floor(pick * coats.length)];
  const root = new THREE.Group(), body = new THREE.Group(); root.add(body);
  const s = cat ? .78 : 1.0;   // bigger than before: in a pet video the animal is the star
  const torso = at(box(.46 * s, .4 * s, .86 * s, col, .1), 0, .5 * s, 0);
  const dark = C(col).getHSL({}).l < .3;
  if (cat && !dark) for (const z of [-.2, 0, .2]) body.add(at(box(.47 * s, .06 * s, .08 * s, alt, .02), 0, .7 * s, z * s));   // tabby stripes
  if (cat && dark) body.add(at(box(.3 * s, .26 * s, .1 * s, alt, .04), 0, .48 * s, .4 * s));                                        // white chest
  if (!cat) body.add(at(box(.3 * s, .2 * s, .5 * s, alt === '#b8763c' ? alt : col, .06), 0, .38 * s, .1 * s));          // chest
  const head = new THREE.Group(); at(head, 0, .86 * s, .44 * s);
  head.add(box(.5 * s, .44 * s, .44 * s, col, .1));
  const face = new THREE.Mesh(new THREE.PlaneGeometry(.48 * s, .42 * s), new THREE.MeshBasicMaterial({ transparent: true }));
  at(face, 0, 0, .225 * s); head.add(face);
  if (cat) {   // pointed ears: a wide block with a narrow one on top, pink inside
    for (const x of [-.16, .16]) { head.add(at(box(.15 * s, .1 * s, .08 * s, col, .02), x * s, .27 * s, -.04 * s), at(box(.08 * s, .09 * s, .08 * s, col, .02), x * s, .36 * s, -.04 * s),
      at(box(.07 * s, .08 * s, .01 * s, '#f6a8b4', .01), x * s, .29 * s, 0)); }
  } else {     // a snout with a black nose, ears hanging down the sides
    head.add(at(box(.26 * s, .18 * s, .2 * s, alt === '#b8763c' ? alt : col, .06), 0, -.1 * s, .3 * s), at(box(.1 * s, .07 * s, .05 * s, '#1d1a18', .02), 0, -.03 * s, .41 * s));
    for (const x of [-.27, .27]) head.add(at(box(.08 * s, .3 * s, .2 * s, alt, .04), x * s, -.02 * s, -.04 * s));
  }
  const legs = [[-.15, .3], [.15, .3], [-.15, -.3], [.15, -.3]].map(([x, z]) => { const l = group(at(box(.13 * s, .32 * s, .13 * s, col, .04), 0, -.16 * s, 0)); at(l, x * s, .32 * s, z * s); body.add(l); return l; });
  const tail = cat ? group(at(box(.08 * s, .5 * s, .08 * s, col, .03), 0, .25 * s, 0), at(box(.08 * s, .08 * s, .16 * s, alt, .03), 0, .5 * s, .06 * s))
                   : group(at(box(.09 * s, .09 * s, .36 * s, col, .03), 0, 0, -.18 * s));
  at(tail, 0, .62 * s, -.42 * s); tail.rotation.x = cat ? -.25 : -.9;
  body.add(torso, head, tail);
  const emote = new THREE.Group(); at(emote, 0, 1.5 * s, .3 * s); root.add(emote);
  const paint = petFace(cat, col, dark), faces = {};
  const look = name => { const key = ['sleep', 'calm'].includes(name) ? 'sleep' : name === 'happy' ? 'happy' : 'open'; faces[key] ||= paint(key);
    if (face.material.map !== faces[key]) { face.material.map = faces[key]; face.material.needsUpdate = true; } };
  look('neutral');
  return { root, body, legL: legs[0], legR: legs[1], armL: legs[2], armR: legs[3], head, emote, hold: new THREE.Group(), look, s, kind, pet: true, tail, face, height: 1.25 * s };
}

// ---------------------------------------------------------------- props
// A model designed for one video: a list of boxes [w, h, d, x, y, z, color, glow?], standing on y = 0.
function buildModel(boxes) {
  const g = new THREE.Group();
  for (const [w, h, d, x, y, z, c, glow] of boxes) g.add(at(box(w, h, d, c, Math.min(.06, Math.min(w, h, d) / 3), glow ? { emissive: C(c), emissiveIntensity: .5 } : undefined), x, y, z));
  return g;
}
function prop(name) {
  if (shot && shot.models && shot.models[name]) return buildModel(shot.models[name]);
  const g = new THREE.Group();
  const add = (...m) => { m.forEach(x => g.add(x)); return g; };
  switch (name) {
    case 'suitcase': return add(at(box(.5, .66, .26, '#3f6fb5'), 0, .4, 0), at(box(.2, .2, .04, '#2b2b2b', .02), 0, .86, 0), at(box(.06, .08, .06, '#222', .02), -.18, .04, 0), at(box(.06, .08, .06, '#222', .02), .18, .04, 0));
    case 'cup': return add(at(box(.13, .15, .13, '#ffffff', .03), 0, .075, 0), at(box(.1, .02, .1, '#7a4b2a', .01), 0, .145, 0));
    case 'wine': return add(at(box(.04, .16, .04, '#dfe9f2', .01), 0, .08, 0), at(box(.13, .14, .13, '#a8273f', .04, { transparent: true, opacity: .85 }), 0, .23, 0));
    case 'book': return add(at(box(.26, .05, .34, '#e0574f', .01), 0, .03, 0), at(box(.24, .03, .32, '#fffaf0', .01), 0, .05, 0));
    case 'laptop': return add(at(box(.44, .03, .3, '#b8c0cc', .01), 0, .015, 0), at(box(.44, .3, .03, '#2c3140', .01), 0, .17, -.15), at(box(.38, .24, .01, '#7fd1ff', .005, { emissive: C('#3fa9f5'), emissiveIntensity: .6 }), 0, .17, -.133));
    case 'phone': return add(at(box(.1, .2, .02, '#20242c', .01), 0, 0, 0), at(box(.085, .17, .005, '#8fd3ff', .004, { emissive: C('#4fb0ff'), emissiveIntensity: .7 }), 0, 0, .012));
    case 'plate': return add(at(box(.3, .03, .3, '#ffffff', .014), 0, .015, 0), at(box(.14, .08, .14, '#e79a4c', .03), 0, .07, 0));
    case 'dumbbell': return add(at(box(.3, .05, .05, '#777', .02), 0, .09, 0), at(box(.08, .18, .18, '#333', .03), -.17, .09, 0), at(box(.08, .18, .18, '#333', .03), .17, .09, 0));
    case 'clock': return add(at(box(.36, .36, .06, '#ffffff', .1), 0, 0, 0), at(box(.03, .13, .02, '#333', .01), 0, .05, .04), at(box(.1, .03, .02, '#e0574f', .01), .04, 0, .04));
    case 'pills': return add(at(box(.16, .22, .16, '#ffffff', .04), 0, .11, 0), at(box(.17, .06, .17, '#f25f5c', .03), 0, .24, 0));
    case 'ball': return add(at(box(.24, .24, .24, '#ff8a5b', .11), 0, .12, 0));
    case 'gift': return add(at(box(.3, .26, .3, '#ef5d7a'), 0, .13, 0), at(box(.32, .06, .06, '#ffd166', .01), 0, .2, 0), at(box(.06, .06, .32, '#ffd166', .01), 0, .2, 0));
    case 'crib': return add(at(box(.9, .1, .5, '#f6e7c8'), 0, .3, 0), ...[-.42, .42].map(x => at(box(.06, .5, .5, '#e9d3a5', .02), x, .5, 0)), at(box(.9, .5, .05, '#e9d3a5', .02), 0, .5, -.24));
    default: return g;
  }
}

// ---------------------------------------------------------------- stages: a floor, a back wall, furniture, named spots
const STAGES = {
  living_room(S) {
    S.colors('#f3e9dc', '#cfe3d4', '#e9c9a8');
    S.add(at(box(2.6, .46, 1.0, '#7fb69a'), 0, .33, -1.6), at(box(2.6, .7, .28, '#6aa88a'), 0, .75, -2.0), at(box(.3, .7, 1.0, '#6aa88a'), -1.45, .55, -1.6), at(box(.3, .7, 1.0, '#6aa88a'), 1.45, .55, -1.6));
    S.add(at(box(2.4, .02, 1.6, '#f6b7a6', .01), 0, .012, .2));                                         // rug
    S.add(at(box(.9, .34, .5, '#c79a6b'), 0, .19, -.3));                                                // coffee table
    S.add(at(box(.08, 1.5, .08, '#8a8a8a', .03), 2.3, .75, -1.9), at(box(.5, .4, .5, '#fff3c4', .12, { emissive: C('#ffe08a'), emissiveIntensity: .5 }), 2.3, 1.6, -1.9));
    S.window(-2.0, 2.0); S.frame(1.2, 2.3, '#f2a65a');
    S.spots({ sofa_left: [-.7, -1.5, 'sit'], sofa_right: [.7, -1.5, 'sit'], sofa: [0, -1.5, 'sit'], center: [0, .6], left: [-1.6, .5], right: [1.6, .5], door: [3.0, .2], table: [0, -.3, 'top', .36] });
  },
  bedroom(S) {
    S.colors('#efe4f3', '#dcd0ea', '#d9b99b');
    S.add(at(box(2.2, .4, 2.6, '#f7f3ee'), -.4, .32, -1.2), at(box(2.3, .9, .2, '#b98c6a'), -.4, .6, -2.5), at(box(2.2, .16, 1.5, '#f6a6b8'), -.4, .56, -.7), at(box(.8, .14, .5, '#ffffff', .06), -.4, .6, -2.05));
    S.add(at(box(.6, .56, .5, '#c79a6b'), 1.5, .28, -2.1), at(box(.26, .34, .26, '#fff3c4', .08, { emissive: C('#ffe08a'), emissiveIntensity: .6 }), 1.5, .76, -2.1));
    S.window(1.9, 2.0); S.frame(-2.0, 2.2, '#8fb8de');
    S.spots({ bed: [-.4, -1.2, 'lie', .56], bed_edge: [-.4, .25, 'sit'], center: [.9, .6], left: [-1.8, .7], right: [1.9, .6], door: [3.0, .3], nightstand: [1.5, -2.1, 'top', .58] });
  },
  kitchen(S) {
    S.colors('#fbf3e4', '#f6dfb8', '#d8b48a');
    S.add(at(box(5.2, .9, .6, '#f0f0f0'), 0, .45, -2.2), at(box(5.2, .06, .66, '#b98c6a', .02), 0, .93, -2.2), at(box(5.2, .7, .4, '#e8cfa5'), 0, 2.4, -2.35));
    S.add(at(box(1.8, .08, 1.0, '#c79a6b', .03), 0, .76, .1), ...[[-.8, -.3], [.8, -.3], [-.8, .5], [.8, .5]].map(([x, z]) => at(box(.08, .74, .08, '#a67c52', .02), x, .37, z)));
    S.add(at(box(.44, .46, .44, '#e28f6f'), -1.35, .25, .1), at(box(.44, .46, .44, '#e28f6f'), 1.35, .25, .1));
    S.window(0, 2.0);
    S.spots({ chair_left: [-1.35, .1, 'sit', 0, 55], chair_right: [1.35, .1, 'sit', 0, -55], counter: [0, -1.5], center: [0, 1.2], left: [-2.0, .9], right: [2.0, .9], table: [0, .1, 'top', .8], door: [3.0, .6] });
  },
  office(S) {
    S.colors('#e8eef5', '#cfd9e6', '#b9c2cf');
    S.add(at(box(1.7, .07, .8, '#d6b58c', .02), -.2, .74, -.9), ...[[-.95, -1.2], [.55, -1.2], [-.95, -.6], [.55, -.6]].map(([x, z]) => at(box(.07, .72, .07, '#8d6e4a', .02), x, .36, z)));
    S.add(at(box(.5, .46, .5, '#4a5a78'), -.2, .25, -1.65), at(box(.5, .7, .1, '#4a5a78'), -.2, .8, -1.92));
    S.add(at(box(1.0, 1.9, .4, '#c9b08a'), 2.1, .95, -2.2), ...[.5, 1.0, 1.5].map(y => at(box(.9, .18, .3, ['#e0574f', '#5b8def', '#4fc3a1'][Math.round(y * 2) % 3], .02), 2.1, y, -2.15)));
    S.window(-1.9, 2.0); S.frame(.6, 2.3, '#9bb7d4');
    S.spots({ desk_chair: [-.2, -1.6, 'sit', 0, 0], desk: [-.2, -.9, 'top', .78], center: [1.0, .6], left: [-1.8, .6], right: [1.9, .5], door: [3.0, .3] });
  },
  cafe(S) {
    S.colors('#f6ead7', '#e7cfae', '#b98c6a');
    S.add(at(box(.9, .06, .9, '#ffffff', .03), 0, .76, -.4), at(box(.12, .74, .12, '#8d6e4a', .03), 0, .37, -.4));
    S.add(at(box(.44, .46, .44, '#d98c5f'), -1.0, .25, -.4), at(box(.44, .46, .44, '#d98c5f'), 1.0, .25, -.4));
    S.add(at(box(3.4, 1.0, .6, '#8d6e4a'), -1.2, .5, -2.3), at(box(1.0, .6, .5, '#3d3d3d'), -1.8, 1.3, -2.3));
    S.window(1.8, 2.0); S.frame(-.4, 2.4, '#e9a15b');
    S.spots({ seat_left: [-1.0, -.4, 'sit', 0, 55], seat_right: [1.0, -.4, 'sit', 0, -55], table: [0, -.4, 'top', .8], center: [0, 1.0], left: [-2.0, .9], right: [2.0, .9], door: [3.0, .6], counter: [-1.2, -1.6] });
  },
  park(S) {
    S.colors('#bfe3f5', '#bfe3f5', '#a9d18e', true);
    const tree = (x, z, h) => S.add(at(box(.24, h, .24, '#8d6e4a', .05), x, h / 2, z), at(box(1.1, 1.0, 1.1, '#6dbb6d', .2), x, h + .3, z), at(box(.8, .7, .8, '#84cc7a', .2), x + .1, h + 1.0, z));
    tree(-1.35, -3.4, 1.3); tree(1.3, -3.1, 1.6); tree(-3.1, -2.6, 1.1); tree(3.2, -3.6, 1.2);   // between the spots, not behind a head
    S.add(at(box(1.6, .1, .5, '#c79a6b', .03), 0, .46, -1.2), at(box(1.6, .5, .08, '#c79a6b', .03), 0, .8, -1.44), at(box(.1, .44, .5, '#8d6e4a', .02), -.7, .22, -1.2), at(box(.1, .44, .5, '#8d6e4a', .02), .7, .22, -1.2));
    S.add(at(box(8, .02, 1.3, '#e7d6b5', .005), 0, .011, .6));
    S.spots({ bench_left: [-.4, -1.1, 'sit'], bench_right: [.4, -1.1, 'sit'], bench: [0, -1.1, 'sit'], path_left: [-2.2, .6], path_right: [2.2, .6], center: [0, .6], far_left: [-3.4, .6], far_right: [3.4, .6] });
  },
  street(S) {
    S.colors('#cfe6f7', '#cfe6f7', '#9aa3ad', true);
    const house = (x, w, h, c) => S.add(at(box(w, h, 1.2, c, .04), x, h / 2, -3.0), ...[0, 1].map(i => at(box(.4, .5, .05, '#ffe9a8', .02, { emissive: C('#ffd66b'), emissiveIntensity: .35 }), x - w / 4 + i * w / 2, h * .62, -2.38)));
    house(-2.4, 2.0, 3.0, '#f2c6a0'); house(-.1, 2.2, 3.8, '#c9d8ee'); house(2.4, 2.0, 2.6, '#f4b6b6');
    S.add(at(box(9, .12, 1.4, '#d9d2c5', .02), 0, .06, -1.6), at(box(.1, 2.2, .1, '#555', .03), 1.4, 1.1, -1.4), at(box(.3, .16, .3, '#fff3c4', .05, { emissive: C('#ffe08a'), emissiveIntensity: .7 }), 1.4, 2.25, -1.4));
    S.spots({ sidewalk_left: [-1.6, -1.2], sidewalk_right: [1.0, -1.2], center: [0, .2], left: [-2.4, .3], right: [2.4, .3], far_left: [-3.6, .3], far_right: [3.6, .3] });
  },
  lab(S) {
    S.colors('#eaf3f7', '#d5e6ee', '#c3ccd4');
    S.add(at(box(3.2, .9, .8, '#f4f6f8'), 0, .45, -1.4), at(box(3.2, .06, .86, '#8fa3b5', .02), 0, .93, -1.4));
    [[-1.1, '#7fd1ff'], [-.6, '#ffa8c5'], [-.1, '#b6f09c']].forEach(([x, c]) => S.add(at(box(.16, .3, .16, c, .05, { transparent: true, opacity: .8 }), x, 1.12, -1.4)));
    S.add(at(box(.5, .4, .4, '#3a4252'), .9, 1.16, -1.5), at(box(.42, .3, .02, '#8ff0c5', .01, { emissive: C('#39d98a'), emissiveIntensity: .6 }), .9, 1.18, -1.29));
    S.add(at(box(1.0, 1.9, .4, '#dfe7ee'), -2.3, .95, -2.3)); S.window(2.0, 2.0);
    S.spots({ bench_left: [-.9, -.7], bench_right: [.9, -.7], bench: [0, -1.4, 'top', .96], center: [0, .7], left: [-1.9, .7], right: [1.9, .7], door: [3.0, .4] });
  },
  classroom(S) {
    S.colors('#f4f0e6', '#dfe8d4', '#c9a57c');
    S.add(at(box(3.4, 1.5, .08, '#3f6b55', .02), 0, 1.75, -2.44), at(box(3.5, .08, .12, '#c79a6b', .02), 0, .98, -2.4));
    [[-1.2, 0], [0, 0], [1.2, 0]].forEach(([x, z]) => S.add(at(box(.8, .06, .5, '#d6b58c', .02), x, .6, z), at(box(.06, .58, .06, '#8d6e4a', .02), x - .32, .3, z), at(box(.06, .58, .06, '#8d6e4a', .02), x + .32, .3, z), at(box(.36, .36, .36, '#7aa7d9'), x, .2, z - .6)));
    S.spots({ teacher: [-2.3, -.9], seat_left: [-1.2, -.6, 'sit', 0, 0], seat_mid: [0, -.6, 'sit', 0, 0], seat_right: [1.2, -.6, 'sit', 0, 0], center: [0, 1.4], left: [-2.2, 1.0], right: [2.2, 1.0], door: [3.0, .6] });
  },
  clinic(S) {
    S.colors('#f2f7f9', '#d7ebe6', '#cfd6dc');
    S.add(at(box(2.0, .5, .9, '#ffffff'), -.8, .45, -1.4), at(box(2.0, .1, .9, '#9ad0c2', .03), -.8, .73, -1.4), at(box(.5, .14, .7, '#ffffff', .06), -1.5, .84, -1.4));
    S.add(at(box(1.1, .07, .6, '#d6b58c', .02), 1.5, .74, -1.9), at(box(.07, .72, .07, '#8d6e4a', .02), 1.05, .36, -1.9), at(box(.07, .72, .07, '#8d6e4a', .02), 1.95, .36, -1.9), at(box(.44, .46, .44, '#6fa8dc'), 1.5, .25, -1.2));
    S.frame(-.2, 2.3, '#f25f5c'); S.window(2.2, 2.0);
    S.spots({ bed: [-.8, -1.4, 'lie', .78], doctor_seat: [1.5, -1.2, 'sit', 0, -70], center: [.4, .5], left: [-1.9, .6], right: [1.9, .6], door: [3.0, .4], desk: [1.5, -1.9, 'top', .78] });
  },
  gym(S) {
    S.colors('#eef1f5', '#dbe3ee', '#8f9aa8');
    S.add(at(box(1.0, .12, 2.0, '#e0574f', .04), -1.4, .06, -.6), at(box(1.6, .16, .7, '#3a4252'), 1.3, .3, -1.6), at(box(.1, .9, .1, '#777', .03), .6, .45, -1.6), at(box(.1, .9, .1, '#777', .03), 2.0, .45, -1.6));
    S.add(at(box(3.0, 1.6, .06, '#cfe6f7', .02, { transparent: true, opacity: .55 }), 0, 1.6, -2.44));
    S.spots({ mat: [-1.4, -.6], bench: [1.3, -1.6, 'sit', .0], center: [0, .6], left: [-2.2, .7], right: [2.2, .7], door: [3.0, .4] });
  },
};

// ---------------------------------------------------------------- one shot
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(30, W / H, .1, 100);
let shot = null, actors = {}, spots = {}, stageBox = null, sun = null, placed = [];

function buildStage(name, time, custom) {
  const g = new THREE.Group(); scene.add(g);
  const S = {
    add: (...m) => m.forEach(x => g.add(x)),
    colors(wall, wall2, floor, outdoor) {
      const night = time === 'night', eve = time === 'evening';
      const tint = c => C(c).multiply(C(night ? '#8f9bc8' : eve ? '#ffe2c8' : '#ffffff'));
      const f = new THREE.Mesh(new THREE.PlaneGeometry(40, 40), new THREE.MeshStandardMaterial({ color: tint(floor), roughness: 1 })); f.rotation.x = -Math.PI / 2; f.receiveShadow = true; g.add(f);
      if (!outdoor) { const w = new THREE.Mesh(new THREE.PlaneGeometry(40, 9), new THREE.MeshStandardMaterial({ color: tint(wall), roughness: 1 })); at(w, 0, 4.5, -2.5); w.receiveShadow = true; g.add(w); g.add(at(box(40, .16, .06, '#ffffff', .02), 0, .08, -2.46)); }
      scene.background = tint(outdoor ? (night ? '#27325a' : eve ? '#f7b98a' : wall) : wall2);
      S.outdoor = outdoor;
    },
    window(x, y) { const night = time === 'night', sky = night ? '#2b3a67' : time === 'evening' ? '#f7b267' : '#aee0ff'; g.add(at(box(1.3, 1.5, .06, '#ffffff', .03), x, y, -2.47), at(box(1.14, 1.34, .04, sky, .02, { emissive: C(sky), emissiveIntensity: night ? .25 : .55 }), x, y, -2.45), at(box(.05, 1.34, .05, '#ffffff', .01), x, y, -2.43), at(box(1.14, .05, .05, '#ffffff', .01), x, y, -2.43)); },
    frame(x, y, c) { g.add(at(box(.7, .56, .05, '#ffffff', .02), x, y, -2.46), at(box(.58, .44, .03, c, .02), x, y, -2.44)); },
    spots(table) { spots = table; },
  };
  if (custom) {   // a set designed for this video: built on one of the stages above, or on a bare room
    if (STAGES[custom.base]) STAGES[custom.base](S);
    else { S.colors(custom.wall || '#efe8de', custom.wall || '#efe8de', custom.floor || '#d8c3a5', !!custom.outdoor); spots = { center: [0, .6], left: [-1.8, .6], right: [1.8, .6] }; }
    for (const [w, h, d, x, y, z, c, glow] of custom.boxes || []) g.add(at(box(w, h, d, c, Math.min(.06, Math.min(w, h, d) / 3), glow ? { emissive: C(c), emissiveIntensity: .5 } : undefined), x, y, z));
    for (const [x, y] of custom.windows || []) S.window(x, y);
    spots = { ...spots, ...(custom.spots || {}) };
  } else (STAGES[name] || STAGES.living_room)(S);
  const night = time === 'night', eve = time === 'evening';
  scene.add(new THREE.HemisphereLight(night ? '#aab8ea' : '#ffffff', night ? '#4a5070' : '#e8dccb', night ? 1.15 : 1.25));
  sun = new THREE.DirectionalLight(night ? '#b8c6ff' : eve ? '#ffcf9a' : '#fff4e0', night ? .9 : 1.9);
  sun.position.set(3.5, 6.5, 5); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -6, right: 6, top: 6, bottom: -4, near: .5, far: 20 }); sun.shadow.bias = -.0006; sun.shadow.radius = 5;
  scene.add(sun);
  return g;
}
function spot(name, fallback = [0, .6]) { return spots[name] || fallback; }

window.loadShot = async function (spec) {
  while (scene.children.length) scene.remove(scene.children[0]);
  shot = spec; actors = {}; placed = [];
  stageBox = buildStage(spec.stage, spec.time || 'day', spec.set);
  // spec.rig: people are ordinary humans (rig/people.js, 2026-11-19); otherwise, and for pets, the block figures
  const rigged = c => spec.rig && People.RIGGED.has(c.kind);
  if (spec.rig) await People.prepare((spec.cast || []).filter(rigged).map(c => c.kind));
  for (const [i, c] of (spec.cast || []).entries()) {
    let a;
    if (rigged(c)) {
      a = await People.make(c.kind, c.id, c.model);
      a.emote = new THREE.Group(); a.emoteY = a.height / a.s + .3; a.emote.position.set(0, a.emoteY, 0); a.root.add(a.emote);
      a.head = a.B.Head; a.body = a.root; a.look = () => {};
    } else a = (c.kind === 'cat' || c.kind === 'dog') ? makePet(c.kind, c.id) : makePerson(c.kind, c.id, c.outfit || {});
    a.spec = c; a.i = i; actors[c.id] = a; scene.add(a.root);
    if (c.holds) { const p = prop(c.holds); if (!a.rig) p.scale.setScalar(a.s); (a.rig && ['eat', 'drink'].includes(c.action) ? a.holdL : a.hold).add(p); }
    if (c.emote && EMOTES[c.emote]) { a.emoji = emojiSprite(EMOTES[c.emote], .36); a.emote.add(a.emoji); }
  }
  (spec.props || []).forEach(p => {
    const [x, z, kind, y] = spot(p.at, [0, 0]); const o = prop(p.kind); const lift = kind === 'top' || kind === 'lie' ? (y || .8) : 0;
    at(o, x + (p.dx || 0), lift, z + (p.dz || 0)); if (p.scale) o.scale.setScalar(p.scale); scene.add(o); placed.push(o);
    o.traverse(m => { m.userData.owner = 'prop:' + p.kind; });
  });
  stageBox.traverse(m => { m.userData.owner = 'set'; });
  for (const a of Object.values(actors)) { a.root.traverse(m => { m.userData.owner = a.spec.id; }); for (const h of [a.hold, a.holdL]) if (h) h.traverse(m => { m.userData.owner = 'held:' + a.spec.id; }); }
  return true;
};

// What is wrong with the picture at second t, measured rather than judged (2026-11-17: the look by eye let props
// over faces through). Rays from the camera to five points on each face: a face counts as covered when three or
// more of them hit something else first (a prop, furniture, another figure, a held thing). Also: a head outside
// the picture, a face turned away from the camera.
const ray = new THREE.Raycaster();
window.checkFrame = function (t) {
  window.renderFrame(t);
  scene.updateMatrixWorld(true);
  const problems = [], solid = [];
  scene.traverse(m => { if (m.isMesh && m.visible) solid.push(m); });
  const boxes = placed.map(o => [o.userData.owner || (o.children[0] && o.children[0].userData.owner), new THREE.Box3().setFromObject(o)]);
  const cam = camera.position.clone();
  const blocked = (pt, who) => {   // what the camera sees in front of pt, if it is not the figure itself
    const dir = pt.clone().sub(cam); const dist = dir.length(); ray.set(cam, dir.normalize()); ray.far = dist - .01;
    const hit = ray.intersectObjects(solid, false).find(h => h.object.userData.owner !== who || h.object.userData.face);
    return hit && !hit.object.userData.face ? (hit.object.userData.owner || 'something') : null;
  };
  for (const a of Object.values(actors)) {
    const g = a.face.geometry.parameters, who = a.spec.id; a.face.userData.face = true;
    const facePt = (u, v) => a.face.localToWorld(new THREE.Vector3(u * g.width, v * g.height, .002));
    const eyes = [[-.19, .03], [.19, .03]].map(([u, v]) => blocked(facePt(u, v), who));
    const grid = [];
    for (const u of [-.3, 0, .3]) for (const v of [-.3, 0, .25]) grid.push(blocked(facePt(u, v), who));
    const by = [...new Set([...eyes, ...grid].filter(Boolean))];
    if (eyes.every(Boolean) || grid.filter(Boolean).length >= 4) problems.push(`${who} face covered by ${by.join(', ')}`);
    const head = a.head.getWorldPosition(new THREE.Vector3());
    for (const [owner, box] of boxes) if (box.containsPoint(head)) problems.push(`${who} head inside ${owner}`);
    const mode = place(a, t, shot.dur || 4).mode;
    if (!a.pet && !a.lying && mode !== 'sit' && mode !== 'sitfloor') {   // a standing body hidden behind a prop (a desk, a laptop or a plate in front of someone seated is normal)
      const body = a.rig ? [-.12, 0, .12].map(x => blocked(a.B.Chest.getWorldPosition(new THREE.Vector3()).add(new THREE.Vector3(x, -.12, .14).applyAxisAngle(new THREE.Vector3(0, 1, 0), a.root.rotation.y)), who))
                         : [-.15, 0, .15].map(x => blocked(a.body.localToWorld(new THREE.Vector3(x * a.s, .78 * a.s, .17 * a.s)), who));
      const props = body.filter(o => o && o.startsWith('prop:'));
      if (props.length >= 2) problems.push(`${who} body hidden behind ${props[0]}`);
    }
    const c = a.face.getWorldPosition(new THREE.Vector3()).project(camera);
    if (Math.abs(c.x) > .92 || c.y < -.95 || c.y > .92) problems.push(`${who} head out of the picture`);
    else if (shot.frame === 'low' && c.y > .02) problems.push(`${who} head under the text cards`);
    // the captions run across y 1500-1620 of 1920 on every shot: a face there is hidden by them
    if (c.y < -.5 && c.y > -.72) problems.push(`${who} face behind the captions`);
    const n = new THREE.Vector3(0, 0, 1).transformDirection(a.face.matrixWorld);
    const toCam = cam.clone().sub(a.face.getWorldPosition(new THREE.Vector3())).normalize();
    if (n.dot(toCam) < -.1) problems.push(`${who} faces away from the camera`);
  }
  return problems;
};

// Where an actor is and how it is seated at second t.
function place(a, t, dur) {
  const c = a.spec, from = spot(c.at), to = c.to ? spot(c.to) : null;
  const act = c.action || 'idle', moving = to && ['walk', 'run', 'leave', 'enter', 'hug'].includes(act);
  let x = from[0], z = from[1], mode = from[2], lift = from[3] || 0, facing = c.face != null ? rad(c.face) : (from[4] != null ? rad(from[4]) : 0), u = 0;
  if (act === 'sit' || act === 'sleep') mode = mode || (act === 'sleep' ? 'lie' : 'sitfloor');
  if (moving) {
    const t0 = dur * (c.start ?? .08), t1 = dur * (c.end ?? .8); u = smooth(t0, t1, t);
    let tx = to[0], tz = to[1];
    if (act === 'hug' && actors[c.target]) { const o = actors[c.target].root.position; const d = Math.hypot(o.x - x, o.z - z) || 1; tx = o.x - (o.x - x) / d * .55; tz = o.z - (o.z - z) / d * .55; }
    const nx = lerp(x, tx, u), nz = lerp(z, tz, u);
    // while walking the figure is turned part of the way towards us: in full profile a box head shows no face
    if (u > 0 && u < 1) facing = Math.atan2(tx - x, tz - z) * .55;
    else if (u >= 1 && c.target && actors[c.target]) { const o = actors[c.target].root.position; facing = Math.atan2(o.x - nx, o.z - nz); }
    x = nx; z = nz; mode = u >= 1 ? to[2] : null; lift = u >= 1 ? (to[3] || 0) : 0;
  } else if (c.target && actors[c.target] && c.face == null && mode !== 'sit' && mode !== 'lie') {
    const o = actors[c.target].root.position; facing = Math.atan2(o.x - x, o.z - z);
  }
  // never the back to the camera: someone facing a figure behind them turns only part of the way
  if (c.face == null && !(u > 0 && u < 1)) facing = clamp(Math.atan2(Math.sin(facing), Math.cos(facing)), -1.2, 1.2);
  return { x, z, mode, lift, facing, u, moving, act };
}

window.renderFrame = function (t) {
  const dur = shot.dur || 4;
  for (const a of Object.values(actors)) {
    const c = a.spec, p = place(a, t, dur), s = a.s, ph = hash(c.id) * 6.28;
    const breathe = Math.sin(t * 2.2 + ph) * .012;
    a.root.position.set(p.x, 0, p.z); a.root.rotation.set(0, p.facing, 0);
    if (!a.rig) {
      a.body.position.set(0, breathe, 0); a.body.rotation.set(0, 0, 0);
      [a.legL, a.legR, a.armL, a.armR].forEach(l => l.rotation.set(0, 0, 0)); a.head.rotation.set(0, 0, 0);
    }
    let look = c.look || 'neutral';
    const walking = p.moving && p.u > 0 && p.u < 1, speed = p.act === 'run' ? 11 : 7;
    if (a.rig) {
      const seated = p.mode === 'sit' || p.mode === 'sitfloor', lying = !walking && p.mode === 'lie';
      const partner = c.target && actors[c.target] ? actors[c.target] : null;
      People.pose(a, p.act, t, { walking, running: p.act === 'run', seated: seated || lying ? seated : false, partner, holds: !!c.holds });
      a.lying = lying;
      if (seated) {   // the hips on the seat (or a little above the floor)
        const seat = p.mode === 'sit' ? (p.lift || .5) : .02, hips = People.hipHeight(a);
        // forward on the seat, so the knees clear its front and the shins show (on a deep sofa they vanished into it)
        a.root.position.set(p.x, seat + .09 - hips, p.z + (p.mode === 'sit' ? .24 * a.s : 0));
      } else if (lying) {   // on the back along the bed, head to the left, the face turned to the camera
        a.root.position.set(p.x + .85 * a.s, (p.lift || .5) + .12, p.z);
        // on the back (+Y up -> -Z), then turned so the head lies to the left (-X)
        a.root.quaternion.copy(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.PI / 2)
          .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), -Math.PI / 2)));
        People.straightLegs(a); a.root.updateMatrixWorld(true);
        const hb = a.B.Head, turn = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), .7);   // the face turned to the camera
        const world = turn.multiply(hb.getWorldQuaternion(new THREE.Quaternion()));
        hb.quaternion.copy(hb.parent.getWorldQuaternion(new THREE.Quaternion()).invert().multiply(world)); a.root.updateMatrixWorld(true);
      } else a.root.position.set(p.x, p.mode === 'top' ? p.lift : 0, p.z);
      if (!lying) a.root.rotation.set(0, p.facing, 0);
      a.emote.position.set(0, lying ? .4 : a.emoteY, lying ? 0 : 0);
    } else if (a.pet) {
      const sw = walking ? Math.sin(t * speed * 1.3) * .7 : 0;
      a.legL.rotation.x = sw; a.armR.rotation.x = sw; a.legR.rotation.x = -sw; a.armL.rotation.x = -sw;
      a.tail.rotation.y = Math.sin(t * 2.6 + ph) * .45;
      if (p.act === 'sleep' || p.act === 'sit') { a.body.position.y = -.12 * s; a.legL.rotation.x = a.legR.rotation.x = -1.3; a.armL.rotation.x = a.armR.rotation.x = 1.3; if (p.act === 'sleep') { look = 'sleep'; a.head.rotation.x = .3; } }
      if (p.act === 'happy') { a.body.position.y = Math.abs(Math.sin(t * 3.2)) * .07; look = 'happy'; }
      if (p.mode === 'top' || p.mode === 'lie') a.root.position.y = p.lift;
    } else if (walking) {
      const sw = Math.sin(t * speed) * (p.act === 'run' ? 1.0 : .62);
      a.legL.rotation.x = sw; a.legR.rotation.x = -sw; a.armL.rotation.x = -sw * .8; a.armR.rotation.x = sw * .8;
      a.body.position.y = Math.abs(Math.cos(t * speed)) * .04 * s; a.body.rotation.x = p.act === 'run' ? .14 : .03;
      if (c.holds) a.armR.rotation.x = -.25;
    } else {
      if (p.mode === 'sit' || p.mode === 'sitfloor') {
        a.root.position.y = p.mode === 'sit' ? (p.lift || .5) - .5 * s : -.5 * s + .12;
        a.legL.rotation.x = a.legR.rotation.x = -1.45; a.body.position.z = p.mode === 'sit' ? .1 : 0;
      }
      a.lying = !walking && p.mode === 'lie';
      a.emote.position.set(0, a.lying ? .75 : a.emoteY, a.lying ? -a.height * .7 : 0);
      if (p.mode === 'lie') { a.root.position.y = (p.lift || .5) + .17 * s; a.root.rotation.y = Math.PI / 2; a.body.rotation.x = -Math.PI / 2; a.body.position.z = .8 * s; a.head.rotation.y = -.5; }
      const seated = p.mode === 'sit' || p.mode === 'sitfloor' || p.mode === 'lie';
      const beat = Math.sin(t * 3.4 + ph), out = 1;   // armL swings outwards with -z, armR with +z
      if (seated && p.mode !== 'lie') { a.armL.rotation.x = a.armR.rotation.x = -.5; }   // hands on the lap
      else { a.armL.rotation.z = -.05; a.armR.rotation.z = .05; }
      switch (p.act) {
        case 'sleep': look = 'sleep'; break;
        case 'talk': a.head.rotation.x = Math.sin(t * 2.6 + ph) * .05; a.armR.rotation.x = -1.0 + beat * .18; a.armR.rotation.z = .12 * out; break;
        case 'listen': a.head.rotation.x = Math.sin(t * 1.8 + ph) * .07 + .04; break;
        case 'argue': look = 'angry'; a.body.rotation.x = .1; a.armR.rotation.x = -1.6 + beat * .3; a.armL.rotation.x = -1.2 - beat * .25; a.armL.rotation.z = -.2; a.armR.rotation.z = .2; break;
        case 'cry': look = 'cry'; a.head.rotation.x = .3; a.armL.rotation.x = a.armR.rotation.x = -2.25; a.armL.rotation.z = .42; a.armR.rotation.z = -.42; a.body.rotation.x = .05 + Math.sin(t * 2.2) * .02; break;
        case 'sad': look = 'sad'; a.head.rotation.x = .28; a.body.rotation.x = .07; break;
        case 'happy': look = 'happy';
          if (seated) { a.head.rotation.z = Math.sin(t * 2.2 + ph) * .1; a.armR.rotation.x = -1.9; a.armR.rotation.z = .5 + Math.sin(t * 3) * .12; }
          else { a.body.position.y += Math.abs(Math.sin(t * 3 + ph)) * .1 * s; a.armL.rotation.z = -2.3; a.armR.rotation.z = 2.3; }
          break;
        case 'laugh': look = 'happy'; a.head.rotation.x = -.12 + Math.sin(t * 5) * .04; a.body.rotation.x = -.04; break;
        case 'wave': look = 'happy'; a.armR.rotation.z = 2.5 + Math.sin(t * 5) * .28; break;
        case 'think': a.head.rotation.z = .1; a.armR.rotation.x = -2.0; a.armR.rotation.z = -.45; break;
        case 'phone': a.armR.rotation.x = -1.35; a.head.rotation.x = .26; break;
        case 'eat': a.armR.rotation.x = -1.2 - Math.max(0, Math.sin(t * 2.4 + ph)) * .7; a.head.rotation.x = Math.max(0, Math.sin(t * 2.4 + ph)) * .1; break;
        case 'drink': a.armR.rotation.x = -1.3 - Math.max(0, Math.sin(t * 1.5 + ph)) * .8; a.head.rotation.x = -Math.max(0, Math.sin(t * 1.5 + ph)) * .16; break;
        case 'read': a.armL.rotation.x = a.armR.rotation.x = -1.15; a.armL.rotation.z = .28; a.armR.rotation.z = -.28; a.head.rotation.x = .28; break;
        case 'work': a.armL.rotation.x = -1.2 + Math.sin(t * 9 + ph) * .05; a.armR.rotation.x = -1.2 + Math.cos(t * 9 + ph) * .05; a.head.rotation.x = .12; break;
        case 'exercise': { const q = (Math.sin(t * 3.2) + 1) / 2; a.body.position.y -= q * .26 * s; a.legL.rotation.x = a.legR.rotation.x = -q * .9; a.armL.rotation.x = a.armR.rotation.x = -1.5; break; }
        case 'hug': look = 'happy'; a.armL.rotation.x = a.armR.rotation.x = -1.35; a.armL.rotation.z = -.35; a.armR.rotation.z = .35; break;
        case 'nod': a.head.rotation.x = Math.max(0, Math.sin(t * 3.2)) * .26; break;
        case 'shake': a.head.rotation.y = Math.sin(t * 3.6) * .34; break;
        case 'shrug': a.armL.rotation.z = -.75; a.armR.rotation.z = .75; a.armL.rotation.x = a.armR.rotation.x = -.5; a.head.rotation.z = Math.sin(t * 1.6) * .07; break;
        case 'point': a.armR.rotation.x = -1.55; break;
        case 'surprised': look = 'surprised'; a.armL.rotation.z = -.9; a.armR.rotation.z = .9; a.body.rotation.x = -.06; break;
        default: if (!seated) { a.armL.rotation.x = Math.sin(t * 1.5 + ph) * .04; a.armR.rotation.x = -Math.sin(t * 1.5 + ph) * .04; }
      }
      if (c.holds && !['phone', 'eat', 'drink', 'read', 'talk', 'argue', 'cry', 'happy', 'wave', 'hug'].includes(p.act)) a.armR.rotation.x = -.95;
    }
    a.look(look);
    if (a.emoji) { const k = Math.sin(t * 2 + ph); a.emoji.position.y = k * .04; a.emoji.scale.setScalar(.36 * (1 + k * .05) * smooth(0, .35, t - (c.emote_at ?? .15) * dur)); a.emote.rotation.y = -p.facing; }
  }
  // camera: frame the cast (or one of them) for a tall picture, and drift slowly so the shot never stands still
  const cam = shot.camera || 'wide', focusId = cam.startsWith('close:') && actors[cam.slice(6)] ? cam.slice(6) : null;
  let cx = 0, cz = 0, top = 1.2, n = 0, minX = 9, maxX = -9, face = 0;
  for (const a of Object.values(actors)) if (!focusId || a.spec.id === focusId) { const p = a.root.position; cx += p.x; cz += p.z; n++; const reach = a.lying ? a.height * .95 : 0;   // a figure lying down is as wide as it is tall
    minX = Math.min(minX, p.x - reach); maxX = Math.max(maxX, p.x + reach * .25); top = Math.max(top, a.lying ? p.y + .7 : a.height + p.y); face = a.lying ? 0 : a.root.rotation.y; if (a.lying) { cx -= reach * .38; } }
  if (n) { cx /= n; cz /= n; } else { cx = 0; cz = -.8; minX = -1.2; maxX = 1.2; }
  const u = t / (shot.dur || 4), push = shot.push === false ? 0 : 1, side = ((shot.seed ?? 0) % 2 ? 1 : -1);
  const halfH = Math.tan(rad(15)), halfW = halfH * W / H;
  const margin = focusId ? .85 : cam === 'medium' ? .7 : 1.15;   // room for an arm held out and for the drift
  const petClose = focusId && actors[focusId].pet;
  let dist = Math.max(((maxX - minX) / 2 + margin) / halfW, (top * .5 + (focusId ? .45 : .7)) / halfH, petClose ? 3.2 : focusId ? 5.0 : 5.4);
  dist *= 1 - .08 * u * push;
  // aim above the figures: they sit in the lower middle, and the headline and their emotes get the room above
  // frame "low": the shot's text cards take the top of the screen, so the figures go into its lower half
  const low = shot.frame === 'low' ? dist * halfH * .3 : 0;
  const lookY = (petClose ? top * .55 : focusId ? top * .68 : top * .5 + .1) + dist * halfH * (petClose ? .3 : .2) + low, drift = side * (.5 - u) * push * .6;
  if (focusId) { // from the front of the figure, a little to one side
    const ang = face + side * .45 + drift * .12;
    camera.position.set(cx + Math.sin(ang) * dist, lookY + dist * .16, cz + Math.cos(ang) * dist);
  } else camera.position.set(cx + drift * .9, lookY + dist * (cam === 'top' ? .55 : .2), cz + dist);
  camera.lookAt(cx, lookY, cz);
  renderer.render(scene, camera);
};
window.frameData = () => renderer.domElement.toDataURL('image/jpeg', .92).split(',')[1];
window.catalog = () => ({ stages: Object.fromEntries(Object.keys(STAGES).map(k => { let sp = {}; STAGES[k]({ add() { }, colors() { }, window() { }, frame() { }, spots(t) { sp = t; } }); return [k, Object.keys(sp)]; })),
  kinds: [...Object.keys(KINDS), 'cat', 'dog'], emotes: Object.keys(EMOTES) });
window.ready = document.fonts.load('120px "Noto Color Emoji"').catch(() => 0).then(() => true);
