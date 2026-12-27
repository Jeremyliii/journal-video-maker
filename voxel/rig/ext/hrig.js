// Library clips on Quaternius' humanoid-rig characters through upf-gti/retargeting-threejs (Apache-2.0, ./retargeting.js)
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { FBXLoader } from 'three/addons/loaders/FBXLoader.js';
import * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';
import { AnimationRetargeting, applyTPose } from './retargeting.js';

const fingers = (side, src) => {
  const out = {};
  for (const [std, s, t] of [['Thumb', 'thumb', 'Thumb'], ['Index', 'index', 'Index'], ['Middle', 'middle', 'Middle'], ['Ring', 'ring', 'Ring'], ['Pinky', 'pinky', 'Pinky']])
    for (const k of [1, 2, 3]) out[`${side}Hand${std}${k === 1 ? '' : k}`] = src ? `${s}_0${k}_${side === 'L' ? 'l' : 'r'}` : `${t}${k}${side}`;
  return out;
};
// the retargeting library's standard names -> each skeleton's bone names
export const SRC_MAP = { Hips: 'pelvis', BelowStomach: 'spine_01', Stomach: 'spine_02', ShouldersUnion: 'spine_03', Neck: 'neck_01', Head: 'Head',
  LShoulder: 'clavicle_l', LArm: 'upperarm_l', LElbow: 'lowerarm_l', LWrist: 'hand_l', RShoulder: 'clavicle_r', RArm: 'upperarm_r', RElbow: 'lowerarm_r', RWrist: 'hand_r',
  LUpLeg: 'thigh_l', LLeg: 'calf_l', LFoot: 'foot_l', RUpLeg: 'thigh_r', RLeg: 'calf_r', RFoot: 'foot_r', ...fingers('L', true), ...fingers('R', true) };
export const TRG_MAP = { Hips: 'Hips', BelowStomach: 'Abdomen', Stomach: 'Torso', ShouldersUnion: 'Chest', Neck: 'Neck', Head: 'Head',
  LShoulder: 'ShoulderL', LArm: 'UpperArmL', LElbow: 'LowerArmL', LWrist: 'HandL', RShoulder: 'ShoulderR', RArm: 'UpperArmR', RElbow: 'LowerArmR', RWrist: 'HandR',
  LUpLeg: 'UpperLegL', LLeg: 'LowerLegL', LFoot: 'FootL', RUpLeg: 'UpperLegR', RLeg: 'LowerLegR', RFoot: 'FootR', ...fingers('L', false), ...fingers('R', false) };
const NAME_MAP = Object.fromEntries(Object.keys(SRC_MAP).map(k => [SRC_MAP[k], TRG_MAP[k]]));
const SRC_OF = Object.fromEntries(Object.keys(SRC_MAP).map(k => [TRG_MAP[k], SRC_MAP[k]]));

const gl = new GLTFLoader(), fl = new FBXLoader(), cache = {};
const GLTF_TWIN = { M_Casual2: 'M_Casual_2', M_Casual: 'M_Casual_Hoodie', M_Suit: 'M_Suit', M_Worker: 'M_Worker', M_Beach: 'M_Beach', M_Farmer: 'M_Farmer',
  M_Adventurer: 'M_Adventurer', M_King: 'M_King', M_Punk: 'M_Punk', M_Swat: 'M_Swat', M_Spacesuit: 'M_Spacesuit',
  F_Casual: 'F_Casual', F_Formal: 'F_Formal', F_Suit: 'F_Suit', F_Worker: 'F_Worker', F_Adventurer: 'F_Adventurer', F_Medieval: 'F_Medieval',
  F_Punk: 'F_Punk', F_SciFi: 'F_SciFi', F_Soldier: 'F_Soldier', F_Witch: 'F_Witch' };
const loadG = u => (cache[u] ||= new Promise((ok, no) => gl.load(u, ok, undefined, no)));
const loadF = u => (cache[u] ||= new Promise((ok, no) => fl.load(u, ok, undefined, no)));
// one skeleton with every bone, root first: the FBX meshes each carry only part of the bone list
const skeletonOf = o => { let top = null; o.traverse(b => { if (b.isBone && !top && !(b.parent && b.parent.isBone)) top = b; });
  const bones = [], seen = new Set(); top.traverse(b => { if (b.isBone && !seen.has(b.name)) { seen.add(b.name); bones.push(b); } }); return new THREE.Skeleton(bones); };

let lib = null;
export async function library() {
  if (lib) return lib;
  const clips = {}; let src = null;
  for (const f of ['UAL1_Standard.glb', 'UAL2_Standard.glb']) { const g = await loadG('/rig/assets/' + f); src ||= g; for (const c of g.animations) clips[c.name] = c; }
  const scene = SkeletonUtils.clone(src.scene); const skel = skeletonOf(scene);
  applyTPose(skel, SRC_MAP); scene.updateMatrixWorld(true);   // the GitHub library's T-pose for the mannequin
  const restW = Object.fromEntries(skel.bones.map(b => [b.name, b.getWorldQuaternion(new THREE.Quaternion())]));
  const saved = skel.bones.map(b => [b.position.clone(), b.quaternion.clone(), b.scale.clone()]);
  const restore = () => { skel.bones.forEach((b, i) => { b.position.copy(saved[i][0]); b.quaternion.copy(saved[i][1]); b.scale.copy(saved[i][2]); }); scene.updateMatrixWorld(true); };
  const pelvis = skel.bones.find(b => b.name === 'pelvis');
  const top = skel.bones[0], topSaved = saved[0];
  const holdTop = () => { top.position.copy(topSaved[0]); top.quaternion.copy(topSaved[1]); top.scale.copy(topSaved[2]); };
  return (lib = { clips, scene, skel, raw: src, restW, restore, holdTop, pelvis, pelvisRest: pelvis.getWorldPosition(new THREE.Vector3()) });
}

// a character ready to play retargeted clips: { root, mixer, play(name) }
export async function character(file, opts = {}) {
  const L = await library();
  const fbx = await loadF('/rig/hpeople/' + file);
  const root = SkeletonUtils.clone(fbx); root.scale.setScalar(.01);
  // materials from the same character's glTF version, by name: the FBX ones come out darker, and the women's
  // are all marked fully transparent (opacity 0)
  const twin = GLTF_TWIN[file.replace('.fbx', '')];
  const mats = {};
  if (twin) (await loadG('/rig/people/' + twin + '.gltf')).scene.traverse(m => { if (m.isMesh) for (const x of [].concat(m.material)) mats[x.name] ||= x; });
  const fix = x => mats[x.name] || Object.assign(new THREE.MeshStandardMaterial({ color: x.color, roughness: .85 }), { name: x.name });
  root.traverse(m => { if (m.isMesh) m.material = Array.isArray(m.material) ? m.material.map(fix) : fix(m.material); });
  root.traverse(m => { if (m.isMesh) { m.castShadow = true; m.receiveShadow = true; m.frustumCulled = false; } });
  root.updateMatrixWorld(true);
  // three's FBXLoader gives each mesh piece (feet, legs, body, head) its own copy of every bone, nested inside the
  // previous copy; animating one copy then compounds through the others. Bind every piece to one set: the outermost.
  const canon = {}; root.traverse(b => { if (b.isBone && !canon[b.name]) canon[b.name] = b; });
  root.traverse(m => { if (m.isSkinnedMesh) m.skeleton = new THREE.Skeleton(m.skeleton.bones.map(b => canon[b.name]), m.skeleton.boneInverses); });
  // the legs hang from Root (on the floor) in this rig: put them on the Hips, like every other humanoid
  const bone = n => canon[n];
  for (const leg of ['UpperLegL', 'UpperLegR']) bone('Hips').attach(bone(leg));
  root.updateMatrixWorld(true);
  const skel = skeletonOf(root);
  // the characters' own default pose is already a clean T-pose (arms level, legs straight): used as it is
  // Baking: with both skeletons in the same T-pose, every mapped bone takes the source's world-space change from
  // that T-pose, tgtWorld(t) = srcWorld(t) * srcWorld(T)^-1 * tgtWorld(T). (The library's own per-bone conversion
  // tilted the hips and raised the forearms of these FBX files, whose bones use other axis conventions.)
  const tBones = []; bone('Root').traverse(b => { if (b.isBone && canon[b.name] === b) tBones.push(b); });   // parents first, one of each
  const sByName = Object.fromEntries(L.skel.bones.map(b => [b.name, b]));
  const pairs = tBones.map(tb => { const sn = SRC_OF[tb.name], sb = sn && sByName[sn];
    return { tb, sb, tRestW: tb.getWorldQuaternion(new THREE.Quaternion()), restLocal: tb.quaternion.clone(),
      sRestWInv: sb ? L.restW[sn].clone().invert() : null }; });
  const hipsT = bone('Hips'), hipRest = hipsT.position.clone(), rootWInv = bone('Root').getWorldQuaternion(new THREE.Quaternion()).invert();
  const rootScale = bone('Root').getWorldScale(new THREE.Vector3()).x, ratio = hipsT.getWorldPosition(new THREE.Vector3()).y / L.pelvisRest.y;
  const bake = clip => {
    const fps = 30, n = Math.max(2, Math.round(clip.duration * fps) + 1), times = new Float32Array(n);
    const q = pairs.map(() => new Float32Array(n * 4)), pos = new Float32Array(n * 3);
    const m = new THREE.AnimationMixer(L.scene); m.clipAction(clip).play();
    const world = new Map(), tmp = new THREE.Quaternion();
    for (let f = 0; f < n; f++) {
      const t = Math.min(clip.duration, f / fps); times[f] = t; m.setTime(t);
      L.holdTop();   // the clip's own top 'root' rotation would undo the T-pose's (both Z-up conversions): keep the T-pose one
      L.scene.updateMatrixWorld(true); world.clear();
      pairs.forEach((p, i) => {
        const parentW = world.get(p.tb.parent) || p.tb.parent.getWorldQuaternion(new THREE.Quaternion());
        const w = p.sb ? p.sb.getWorldQuaternion(tmp).clone().multiply(p.sRestWInv).multiply(p.tRestW) : parentW.clone().multiply(p.restLocal);
        world.set(p.tb, w);
        parentW.clone().invert().multiply(w).toArray(q[i], f * 4);
      });
      // the hips move with the pelvis, scaled to this body, in the Root's frame (Root is not animated)
      const d = L.pelvis.getWorldPosition(new THREE.Vector3()).sub(L.pelvisRest).multiplyScalar(ratio / rootScale).applyQuaternion(rootWInv);
      hipRest.clone().add(d).toArray(pos, f * 3);
    }
    m.stopAllAction(); m.uncacheRoot(L.scene); L.restore();
    const tracks = pairs.map((p, i) => new THREE.QuaternionKeyframeTrack(p.tb.name + '.quaternion', times, q[i]));
    tracks.push(new THREE.VectorKeyframeTrack('Hips.position', times, pos));
    return new THREE.AnimationClip(clip.name, clip.duration, tracks);
  };
  const mixer = new THREE.AnimationMixer(root), made = {};
  const play = name => { mixer.stopAllAction(); if (name === 'TPOSE') return; made[name] ||= bake(L.clips[name]); mixer.clipAction(made[name]).play(); };
  const debug = (clip, t) => {
    const r = {}; const L2 = L; const m = new THREE.AnimationMixer(L2.scene); m.clipAction(L2.clips[clip]).play(); m.setTime(t); L2.holdTop(); L2.scene.updateMatrixWorld(true);
    const wp = o => o.getWorldPosition(new THREE.Vector3()), by = n => L2.skel.bones.find(b => b.name === n);
    r.srcUp = wp(by('Head')).sub(wp(by('pelvis'))).normalize().toArray().map(x => +x.toFixed(2));
    r.srcHipQ = by('pelvis').getWorldQuaternion(new THREE.Quaternion()).toArray().map(x => +x.toFixed(2));
    r.srcHipRest = L2.restW.pelvis.toArray().map(x => +x.toFixed(2));
    m.stopAllAction(); L2.restore();
    mixer.setTime(t); root.updateMatrixWorld(true);
    r.tgtUp = wp(bone('Head')).sub(wp(bone('Hips'))).normalize().toArray().map(x => +x.toFixed(2));
    r.tgtHipQ = bone('Hips').getWorldQuaternion(new THREE.Quaternion()).toArray().map(x => +x.toFixed(2));
    r.tgtHipRest = pairs.find(p => p.tb.name === 'Hips').tRestW.toArray().map(x => +x.toFixed(2));
    r.srcRestUp = (() => { L2.restore(); return wp(by('Head')).sub(wp(by('pelvis'))).normalize().toArray().map(x => +x.toFixed(2)); })();
    return r;
  };
  return { root, mixer, play, skel, debug, bones: canon };
}
export async function sourceBody() { const L = await library(); return L.scene;
}
