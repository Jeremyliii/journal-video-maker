// Ordinary-looking people for the 3D shots (2026-11-19): Quaternius' Ultimate Modular
// Men/Women in their humanoid-rig version (CC0, normal proportions, everyday clothes), moved by the Universal
// Animation Library's motion capture, baked onto each character by ext/hrig.js (mannequin T-pose from
// upf-gti/retargeting-threejs). Poses the library lacks (crying into the hands, a hand on the chin, holding a book,
// a hug, pointing, a shrug, a wave) are reached with a small two-bone arm solver on top of the captured motion.
// stage.js calls prepare() before a shot, make() for each person, pose() every frame.
import * as THREE from 'three';
import { library, character } from './ext/hrig.js';

// outfits per role (rig/hpeople/*.fbx); one is picked per person by its id, so a person looks the same in every shot
export const OUTFITS = {
  // everyday clothes; suits only for doctors and researchers (a room of dark suits read as a funeral, 2026-11-19)
  man: ['M_Casual2', 'M_Casual', 'M_Beach'],
  woman: ['F_Casual', 'F_Formal'],
  boy: ['M_Casual', 'M_Beach', 'M_Casual2'], girl: ['F_Casual', 'F_Formal'],
  grandpa: ['M_Casual2', 'M_Farmer'], grandma: ['F_Formal', 'F_Casual'],
  doctor: ['M_Suit', 'F_Suit'], student: ['M_Casual', 'F_Casual'],
};
const BUILD = { boy: { scale: .74, head: 1.15 }, girl: { scale: .72, head: 1.15 }, student: { scale: .94 },
  grandpa: { scale: .97, grey: true, stoop: .14 }, grandma: { scale: .93, grey: true, stoop: .12 } };
export const RIGGED = new Set(Object.keys(OUTFITS));
function hashStr(s) { let h = 2166136261; for (const ch of String(s)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619); return (h >>> 0) / 4294967296; }

export async function prepare() { await library(); }

// what each scripted action plays from the library; standing and seated variants
const STAND = {
  idle: 'Idle_Loop', listen: 'Idle_Loop', talk: 'Idle_Talking_Loop', argue: 'Idle_Talking_Loop', phone: 'Idle_TalkingPhone_Loop',
  eat: 'Consume', drink: 'Consume', nod: 'Yes', shake: 'Idle_No_Loop', happy: 'Idle_Loop', laugh: 'Idle_Loop', sad: 'Idle_Loop', cry: 'Idle_Loop',
  think: 'Idle_FoldArms_Loop', read: 'Idle_Loop', hug: 'Idle_Loop', shrug: 'Idle_Loop', point: 'Idle_Loop', surprised: 'Hit_Chest', wave: 'Idle_Loop',
  work: 'PickUp_Table', exercise: 'Jog_Fwd_Loop', sleep: 'Idle_Loop', walk: 'Walk_Loop', leave: 'Walk_Loop', run: 'Jog_Fwd_Loop', sit: 'Sitting_Idle_Loop',
};
const SEATED = { talk: 'Sitting_Talking_Loop', argue: 'Sitting_Talking_Loop', listen: 'Sitting_Idle_Loop' };

export async function make(kind, id, wantFile) {
  const list = OUTFITS[kind] || OUTFITS.man;
  const file = wantFile && list.includes(wantFile) ? wantFile : list[Math.floor(hashStr(id + kind) * list.length)];
  const build = BUILD[kind] || {};
  const c = await character(file + '.fbx');
  const root = new THREE.Group(); root.add(c.root);
  const B = c.bones;
  if (build.grey) c.root.traverse(m => {   // grey hair and eyebrows for the old
    if (!m.isMesh) return;
    const grey = x => { if (!/hair|eyebrow/i.test(x.name)) return x; const y = x.clone(); y.color.set('#d8d8d6'); return y; };
    m.material = Array.isArray(m.material) ? m.material.map(grey) : grey(m.material);
  });
  if (build.head) B.Head.scale.setScalar(build.head);
  root.updateMatrixWorld(true);
  // the face: an invisible plane in front of the head, for the checks in stage.js (rays to the face, facing)
  const head = B.Head, hp = head.getWorldPosition(new THREE.Vector3()), hqi = head.getWorldQuaternion(new THREE.Quaternion()).invert();
  const hs = head.getWorldScale(new THREE.Vector3()).x;
  const face = new THREE.Mesh(new THREE.PlaneGeometry(.15 / hs, .15 / hs), new THREE.MeshBasicMaterial({ visible: false }));
  face.position.copy(new THREE.Vector3(0, .1, .115).divideScalar(hs).applyQuaternion(hqi)); face.quaternion.copy(hqi); head.add(face);
  // the hand that holds things: a point in the right palm, upright when the arm hangs
  const grip = (hand, dx) => { const g = new THREE.Group(), ws = hand.getWorldScale(new THREE.Vector3()).x;
    g.position.copy(hand.worldToLocal(hand.getWorldPosition(new THREE.Vector3()).add(new THREE.Vector3(dx, -.01, .03))));
    g.quaternion.copy(hand.getWorldQuaternion(new THREE.Quaternion()).invert()); g.scale.setScalar(1 / ws); hand.add(g); return g; };
  const hold = grip(B.HandR, -.08), holdL = grip(B.HandL, .08);   // the eating motion lifts the left hand
  const s = build.scale || 1;
  const height = (hp.y + .25) * s;
  // arm lengths and each bone's own direction (the axis its child lies along), for the reach solver
  const wp = o => o.getWorldPosition(new THREE.Vector3());
  const arms = { L: [wp(B.UpperArmL).distanceTo(wp(B.LowerArmL)), wp(B.LowerArmL).distanceTo(wp(B.HandL))],
                 R: [wp(B.UpperArmR).distanceTo(wp(B.LowerArmR)), wp(B.LowerArmR).distanceTo(wp(B.HandR))] };
  const axis = {};
  for (const [b, ch] of [['UpperArmL', 'LowerArmL'], ['LowerArmL', 'HandL'], ['UpperArmR', 'LowerArmR'], ['LowerArmR', 'HandR'],
                         ['UpperLegL', 'LowerLegL'], ['LowerLegL', 'FootL'], ['UpperLegR', 'LowerLegR'], ['LowerLegR', 'FootR']])
    axis[b] = B[ch].position.clone().normalize();
  return { root, char: c, B, face, hold, holdL, s, kind, file, build, height, arms, axis, rig: true, playing: null };
}

// ---------------------------------------------------------------- the arm solver (the person at the origin facing +Z)
const V = (x, y, z) => new THREE.Vector3(x, y, z);
const wpos = o => o.getWorldPosition(new THREE.Vector3());
function aim(a, name, from, to) {   // turn a bone so that its own axis points from -> to
  const bone = a.B[name]; bone.updateWorldMatrix(true, false);
  const wq = bone.getWorldQuaternion(new THREE.Quaternion());
  const cur = a.axis[name].clone().applyQuaternion(wq).normalize();
  const want = to.clone().sub(from).normalize();
  const world = new THREE.Quaternion().setFromUnitVectors(cur, want).multiply(wq);
  bone.quaternion.copy(bone.parent.getWorldQuaternion(new THREE.Quaternion()).invert().multiply(world)); bone.updateWorldMatrix(true, true);
}
function reach(a, side, palm, pole) {   // two-bone solve: the palm of `side` (L/R) to `palm`, elbow towards `pole`
  const [l1, l2] = a.arms[side], up = 'UpperArm' + side, lo = 'LowerArm' + side;
  const S = wpos(a.B[up]), target = palm.clone().sub(palm.clone().sub(S).normalize().multiplyScalar(.08));   // the wrist sits a hand short
  const d = target.clone().sub(S), dist = Math.min(d.length(), (l1 + l2) * .999), dir = d.clone().normalize();
  const cos = (l1 * l1 + dist * dist - l2 * l2) / (2 * l1 * dist), along = l1 * cos, out = Math.sqrt(Math.max(0, l1 * l1 - along * along));
  const bend = pole.clone().sub(S); bend.sub(dir.clone().multiplyScalar(bend.dot(dir))).normalize();
  const E = S.clone().add(dir.clone().multiplyScalar(along)).add(bend.multiplyScalar(out)), T = S.clone().add(dir.clone().multiplyScalar(dist));
  aim(a, up, S, E); aim(a, lo, wpos(a.B[lo]), T);
}
function turn(bone, axis, angle) {   // rotate a bone about a world axis
  const w = new THREE.Quaternion().setFromAxisAngle(axis, angle).multiply(bone.getWorldQuaternion(new THREE.Quaternion()));
  bone.quaternion.copy(bone.parent.getWorldQuaternion(new THREE.Quaternion()).invert().multiply(w)); bone.updateWorldMatrix(true, true);
}
const X = V(1, 0, 0), Z = V(0, 0, 1);

// poses on top of the captured motion, in metres, the person at the origin facing +Z
function overlay(a, act, t) {
  const B = a.B, ph = hashStr(a.root.uuid) * 6.28, head = () => wpos(B.Head);
  const sh = { L: wpos(B.UpperArmL), R: wpos(B.UpperArmR) };
  switch (act) {
    case 'cry': {   // head down, both palms over the eyes, shoulders shaking
      turn(B.Neck, X, .3); turn(B.Chest, X, .1);
      const eyes = head().add(V(0, .1, .14)), sob = Math.sin(t * 9) * .01;
      reach(a, 'L', eyes.clone().add(V(.045, sob, 0)), sh.L.clone().add(V(.35, -.45, .25)));
      reach(a, 'R', eyes.clone().add(V(-.045, sob, 0)), sh.R.clone().add(V(-.35, -.45, .25)));
      break;
    }
    case 'sad': turn(B.Neck, X, .35); turn(B.Chest, X, .12); break;
    case 'think':   // arms folded (the clip), the right hand up on the chin, head a little to the side
      turn(B.Head, Z, -.1);
      reach(a, 'R', head().add(V(-.01, .02, .13)), sh.R.clone().add(V(-.15, -.5, .3)));
      break;
    case 'read': {   // both hands in front of the chest, head down to the book
      turn(B.Neck, X, .32);
      const book = wpos(B.Chest).add(V(0, -.1, .32));
      reach(a, 'L', book.clone().add(V(.1, 0, 0)), sh.L.clone().add(V(.3, -.5, -.1)));
      reach(a, 'R', book.clone().add(V(-.1, 0, 0)), sh.R.clone().add(V(-.3, -.5, -.1)));
      break;
    }
    case 'hug': {   // arms forward and round
      const c = wpos(B.Chest).add(V(0, -.05, .36));
      reach(a, 'L', c.clone().add(V(-.14, 0, .02)), sh.L.clone().add(V(.5, 0, .1)));
      reach(a, 'R', c.clone().add(V(.14, 0, .02)), sh.R.clone().add(V(-.5, 0, .1)));
      break;
    }
    case 'point': reach(a, 'R', sh.R.clone().add(V(-.15, .02, .62)), sh.R.clone().add(V(-.3, -.3, 0))); break;
    case 'wave': {   // the right hand up by the head, waving side to side
      const sw = Math.sin(t * 7 + ph) * .09;
      reach(a, 'R', sh.R.clone().add(V(-.22 + sw, .32, .12)), sh.R.clone().add(V(-.5, -.2, -.1)));
      break;
    }
    case 'shrug': {   // hands out at the waist, palms up, shoulders raised
      turn(B.ShoulderL, Z, .12); turn(B.ShoulderR, Z, -.12); turn(B.Head, Z, Math.sin(t * 1.6) * .08);
      reach(a, 'L', sh.L.clone().add(V(.3, -.4, .25)), sh.L.clone().add(V(.25, -.5, -.3)));
      reach(a, 'R', sh.R.clone().add(V(-.3, -.4, .25)), sh.R.clone().add(V(-.25, -.5, -.3)));
      break;
    }
    case 'laugh':   // a hand on the belly, head back and bobbing
      turn(B.Head, X, -.18 + Math.sin(t * 8 + ph) * .05); turn(B.Chest, X, -.05);
      reach(a, 'R', wpos(B.Abdomen).add(V(.02, 0, .2)), sh.R.clone().add(V(-.3, -.4, .1)));
      break;
    case 'happy': turn(B.Head, X, -.08); turn(B.Chest, X, -.04); break;
    case 'argue': {   // the talking motion, leaning in, the right hand jabbing forward
      turn(B.Chest, X, .1);
      const jab = Math.max(0, Math.sin(t * 5 + ph)) * .1;
      reach(a, 'R', sh.R.clone().add(V(-.1, -.12, .44 + jab)), sh.R.clone().add(V(-.4, -.4, 0)));
      break;
    }
    case 'listen': turn(B.Head, Z, .08 + Math.sin(t * 1.8 + ph) * .04); break;
    case 'sleep': turn(B.Neck, X, .25); break;
  }
  if (a.build.stoop) turn(B.Chest, X, a.build.stoop);
}

// pose for second t of an action; leaves the person at the origin facing +Z (stage.js places it afterwards)
export function pose(a, act, t, { walking, running, seated, holds } = {}) {
  let clip = STAND[act] || STAND.idle;
  if (walking) clip = running ? 'Jog_Fwd_Loop' : (holds ? 'Walk_Carry_Loop' : 'Walk_Loop');
  else if (seated) clip = SEATED[act] || 'Sitting_Idle_Loop';
  if (a.playing !== clip) { a.char.play(clip); a.playing = clip; }
  a.root.position.set(0, 0, 0); a.root.rotation.set(0, 0, 0); a.root.scale.setScalar(1); a.root.updateMatrixWorld(true);
  a.char.mixer.setTime(t + hashStr(a.root.uuid) * 3); a.root.updateMatrixWorld(true);
  if (!walking) overlay(a, act, t);
  a.root.scale.setScalar(a.s); a.root.updateMatrixWorld(true);
}

// legs straight and together under the hips (lying down: a standing motion's knee bend would lift a leg)
export function straightLegs(a) {
  const down = wpos(a.B.Hips).sub(wpos(a.B.Head)).normalize();
  for (const side of ['L', 'R']) {
    const hip = wpos(a.B['UpperLeg' + side]);
    aim(a, 'UpperLeg' + side, hip, hip.clone().add(down)); aim(a, 'LowerLeg' + side, wpos(a.B['LowerLeg' + side]), wpos(a.B['LowerLeg' + side]).add(down));
  }
}

// how high the hips are in the current pose (for putting a seated person on a seat)
export function hipHeight(a) { return wpos(a.B.Hips).y; }
