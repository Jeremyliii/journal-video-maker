// Live retargeting: the Universal Animation Library's mannequin plays an action (hidden); every frame each mapped
// bone of a Quaternius modular character takes the mannequin bone's change from its rest pose, in world space.
// Rests differ (T-pose vs A-pose arms), so each pair is first aligned by bone direction (swing), then the change is applied.
import * as THREE from 'three';

export const MAP = {   // target (Quaternius modular) <- source (UAL mannequin, UE names)
  Body: 'pelvis', Abdomen: 'spine_01', Torso: 'spine_02', Chest: 'spine_03', Neck: 'neck_01', Head: 'Head',
  'Shoulder.L': 'clavicle_l', 'UpperArm.L': 'upperarm_l', 'LowerArm.L': 'lowerarm_l', 'Wrist.L': 'hand_l',
  'Shoulder.R': 'clavicle_r', 'UpperArm.R': 'upperarm_r', 'LowerArm.R': 'lowerarm_r', 'Wrist.R': 'hand_r',
  'UpperLeg.L': 'thigh_l', 'LowerLeg.L': 'calf_l', 'Foot.L': 'foot_l',
  'UpperLeg.R': 'thigh_r', 'LowerLeg.R': 'calf_r', 'Foot.R': 'foot_r',
};
for (const s of ['L', 'R']) {
  const l = s.toLowerCase();  // keys keep their dots here; they are matched through san() below
  for (const [t, f] of [['Index', 'index'], ['Middle', 'middle'], ['Ring', 'ring'], ['Pinky', 'pinky'], ['Thumb', 'thumb']])
    for (const k of [1, 2, 3]) MAP[`${t}${k}.${s}`] = `${f}_0${k}_${l}`;
}
// the child that gives a bone its direction (for the rest alignment)
const NEXT_T = { 'Shoulder.L': 'UpperArm.L', 'UpperArm.L': 'LowerArm.L', 'LowerArm.L': 'Wrist.L', 'Shoulder.R': 'UpperArm.R', 'UpperArm.R': 'LowerArm.R', 'LowerArm.R': 'Wrist.R',
  'UpperLeg.L': 'LowerLeg.L', 'UpperLeg.R': 'LowerLeg.R', Abdomen: 'Torso', Torso: 'Chest', Chest: 'Neck', Neck: 'Head' };
const NEXT_S = { clavicle_l: 'upperarm_l', upperarm_l: 'lowerarm_l', lowerarm_l: 'hand_l', clavicle_r: 'upperarm_r', upperarm_r: 'lowerarm_r', lowerarm_r: 'hand_r',
  thigh_l: 'calf_l', thigh_r: 'calf_r', spine_01: 'spine_02', spine_02: 'spine_03', spine_03: 'neck_01', neck_01: 'Head' };
for (const s of ['L', 'R']) {
  const l = s.toLowerCase();
  for (const [t, f] of [['Index', 'index'], ['Middle', 'middle'], ['Ring', 'ring'], ['Pinky', 'pinky'], ['Thumb', 'thumb']])
    for (const k of [1, 2]) { NEXT_T[`${t}${k}.${s}`] = `${t}${k + 1}.${s}`; NEXT_S[`${f}_0${k}_${l}`] = `${f}_0${k + 1}_${l}`; }
  NEXT_T[`Wrist.${s}`] = `Middle1.${s}`; NEXT_S[`hand_${l}`] = `middle_01_${l}`;
}
// lower legs: their direction comes from the foot's position (the foot hangs on Root in the modular rig)
const LEG_END_T = { 'LowerLeg.L': 'Foot.L', 'LowerLeg.R': 'Foot.R' }, LEG_END_S = { calf_l: 'foot_l', calf_r: 'foot_r' };

for (const k of Object.keys(MAP)) if (k.includes('.')) { MAP[k.replace('.', '')] = MAP[k]; delete MAP[k]; }
for (const T of [NEXT_T, LEG_END_T]) for (const k of Object.keys(T)) if (k.includes('.')) { T[k.replace('.', '')] = T[k]; delete T[k]; }
const wq = o => o.getWorldQuaternion(new THREE.Quaternion());
const wp = o => o.getWorldPosition(new THREE.Vector3());
// three's loader drops dots and the like from node names ("UpperArm.L" -> "UpperArmL"): look bones up by that form
const san = n => n.replace(/[\[\]\.:\/]/g, '');
function bonesOf(root) { const m = {}; root.traverse(o => { if (o.isBone) m[san(o.name)] = o; }); return m; }

export const FINGERS = new Set(Object.keys(MAP).filter(k => /^(Index|Middle|Ring|Pinky|Thumb)/.test(k)));
export const LOWER = new Set(['Body', 'UpperLegL', 'LowerLegL', 'FootL', 'UpperLegR', 'LowerLegR', 'FootR']);
export class Retarget {
  constructor(target, source) {   // both Object3D roots, placed at the origin facing +Z
    this.t = bonesOf(target); this.s = bonesOf(source); this.target = target; this.source = source;
    // the rests are the bind poses: the modular characters' saved node pose is a half-crouched game pose
    for (const r of [target, source]) { const done = new Set(); r.traverse(o => { if (o.isSkinnedMesh && !done.has(o.skeleton)) { done.add(o.skeleton); o.skeleton.pose(); } }); }
    target.updateMatrixWorld(true); source.updateMatrixWorld(true);
    this.pairs = [];
    const order = []; target.traverse(o => { if (o.isBone && MAP[san(o.name)] && this.s[MAP[san(o.name)]]) order.push(san(o.name)); });   // parents first
    for (const tn of order) {
      const sn = MAP[tn], tb = this.t[tn], sb = this.s[sn];
      const tRest = wq(tb), sRest = wq(sb);
      let align = new THREE.Quaternion();
      const tn2 = san(NEXT_T[tn] || LEG_END_T[tn] || ''), sn2 = NEXT_S[sn] || LEG_END_S[sn];
      if (tn2 && sn2 && this.t[tn2] && this.s[sn2]) {
        // turn the target's rest bone onto the source's: its direction, and the side that faces the front
        const thumbT = this.t[tn.replace('Wrist', 'Thumb1')], thumbS = this.s[sn.replace('hand_', 'thumb_01_')];
        const frame = (a, b, thumb) => {
          const d = wp(b).sub(wp(a)).normalize(), f = thumb ? wp(thumb).sub(wp(a)).normalize() : new THREE.Vector3(0, 0, 1);
          if (Math.abs(d.dot(f)) > .95) f.set(0, 1, 0);
          const x = new THREE.Vector3().crossVectors(d, f).normalize(), z = new THREE.Vector3().crossVectors(x, d).normalize();
          return new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(x, d, z));
        };
        const hand = tn.startsWith('Wrist') && thumbT && thumbS;   // a hand: its front is the side the thumb is on
        align = frame(sb, this.s[sn2], hand ? thumbS : null).multiply(frame(tb, this.t[tn2], hand ? thumbT : null).invert());
      }
      const pair = { tn, tb, sb, tRest, sRestInv: sRest.clone().invert(), align, foot: tn.startsWith('Foot'), hips: tn === 'Body' };
      if (pair.foot) {   // the foot hangs on Root (an IK handle): keep it at the end of its shin
        const shin = this.t[tn.replace('Foot', 'LowerLeg')];
        pair.shin = shin; pair.offset = shin.worldToLocal(wp(tb));
      }
      this.pairs.push(pair);
    }
    this.pairs.sort((a, b) => a.foot - b.foot);   // feet last: they follow the ends of the shins
    // sizes: the mannequin's and the character's hip heights, to scale positions
    this.scale = wp(this.t.Body).y / Math.max(.01, wp(this.s.pelvis).y);
    this.hip0T = wp(this.t.Body); this.hip0S = wp(this.s.pelvis);
  }
  // skip: target bone names left as they are (e.g. the fingers, or hips and legs when only the upper body follows)
  apply(skip = null) {
    this.source.updateMatrixWorld(true);
    const tmp = new THREE.Quaternion(), parentQ = new THREE.Quaternion();
    for (const p of this.pairs) {
      if (skip && skip.has(p.tn)) continue;
      // world rotation wanted: source change since rest, applied to the aligned target rest
      const want = wq(p.sb).multiply(p.sRestInv).multiply(p.align.clone().multiply(p.tRest));
      p.tb.parent.updateWorldMatrix(true, false);
      parentQ.copy(wq(p.tb.parent)).invert();
      p.tb.quaternion.copy(tmp.copy(parentQ).multiply(want));
      if (p.hips) {   // the hips go where the mannequin's pelvis goes, scaled to this body
        const world = wp(p.sb).sub(this.hip0S).multiplyScalar(this.scale).add(this.hip0T);
        p.tb.position.copy(p.tb.parent.worldToLocal(world));
      } else if (p.foot) {
        p.shin.updateWorldMatrix(true, false);
        p.tb.position.copy(p.tb.parent.worldToLocal(p.shin.localToWorld(p.offset.clone())));
      }
      p.tb.updateMatrixWorld(true);
    }
  }
}
