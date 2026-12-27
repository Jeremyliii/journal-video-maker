import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';
import { Retarget } from '/rig/retarget.js';
const W = 1080, H = 1920;
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setSize(W, H); renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap; renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.05;
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene(); scene.background = new THREE.Color('#cfe3d4');
const camera = new THREE.PerspectiveCamera(30, W / H, .1, 100);
scene.add(new THREE.HemisphereLight('#ffffff', '#e8dccb', 1.6));
const sun = new THREE.DirectionalLight('#fff4e0', 2.2); sun.position.set(3, 6, 5); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
Object.assign(sun.shadow.camera, { left: -5, right: 5, top: 5, bottom: -3 }); sun.shadow.bias = -.0005; scene.add(sun);
const floor = new THREE.Mesh(new THREE.PlaneGeometry(40, 40), new THREE.MeshStandardMaterial({ color: '#e9c9a8', roughness: 1 })); floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; scene.add(floor);
const loader = new GLTFLoader(); const load = u => new Promise((ok, no) => loader.load(u, ok, undefined, no));
const SHIRT = ['spine_01', 'spine_02', 'spine_03', 'clavicle_l', 'clavicle_r', 'upperarm_l', 'upperarm_r'];
const SLEEVE = ['lowerarm_l', 'lowerarm_r'];
const PANTS = ['pelvis', 'thigh_l', 'thigh_r', 'calf_l', 'calf_r'];
const SHOES = ['foot_l', 'foot_r', 'ball_l', 'ball_r', 'ball_leaf_l', 'ball_leaf_r'];
function dress(body, o) {
  // clothes as a shell of the body itself: the skin mesh again, pushed out along its normals, drawn only where the
  // vertices hang on the garment's bones
  const names = body.skeleton.bones.map(b => b.name), g = body.geometry, n = g.attributes.position.count;
  const si = g.attributes.skinIndex, sw = g.attributes.skinWeight, mask = new Float32Array(n * 3);
  const shirt = new Set([...SHIRT, ...(o.long ? SLEEVE : [])]);
  for (let i = 0; i < n; i++) for (let k = 0; k < 4; k++) {
    const b = names[si.getComponent(i, k)], w = sw.getComponent(i, k);
    if (shirt.has(b)) mask[i * 3] += w; else if (PANTS.has ? 0 : PANTS.includes(b)) mask[i * 3 + 1] += w; else if (SHOES.includes(b)) mask[i * 3 + 2] += w;
  }
  const geo = g.clone(); geo.setAttribute('garment', new THREE.BufferAttribute(mask, 3));
  const mat = new THREE.MeshStandardMaterial({ roughness: .9, metalness: 0 });
  mat.onBeforeCompile = s => {
    s.uniforms.cShirt = { value: new THREE.Color(o.shirt) }; s.uniforms.cPants = { value: new THREE.Color(o.pants) }; s.uniforms.cShoes = { value: new THREE.Color(o.shoes) };
    s.vertexShader = s.vertexShader.replace('#include <common>', '#include <common>\nattribute vec3 garment; varying vec3 vGarment;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvGarment = garment; transformed += normalize(objectNormal) * (garment.x * .016 + garment.y * .011 + garment.z * .014);');
    s.fragmentShader = s.fragmentShader.replace('#include <common>', '#include <common>\nvarying vec3 vGarment; uniform vec3 cShirt; uniform vec3 cPants; uniform vec3 cShoes;')
      .replace('#include <color_fragment>', 'float m = max(vGarment.x, max(vGarment.y, vGarment.z)); if (vGarment.x + vGarment.y + vGarment.z < .55) discard;\n diffuseColor.rgb = vGarment.x >= m ? cShirt : (vGarment.y >= m ? cPants : cShoes);');
  };
  const shell = new THREE.SkinnedMesh(geo, mat); shell.bind(body.skeleton, body.bindMatrix); shell.castShadow = true; shell.receiveShadow = true; shell.frustumCulled = false;
  body.parent.add(shell); return shell;
}
let clips = {}, people = [];
window.ready = (async () => {
  for (const f of ['UAL1_Standard.glb', 'UAL2_Standard.glb']) { const g = await load('/rig/assets/' + f); window.mannequin ||= g; for (const c of g.animations) clips[c.name] = c; }
  window.base = { male: await load('/rig/assets/Superhero_Male_FullBody.gltf'), female: await load('/rig/assets/Superhero_Female_FullBody.gltf') };
  return Object.keys(clips).length;
})();
window.models = {};
window.clipInfo = () => Object.fromEntries(Object.entries(clips).map(([n, c]) => [n, c.duration]));
window.loadModels = async files => { for (const f of files) window.models[f] ||= await load((f.startsWith('A_') ? '/rig/animals/' + f.slice(2) : '/rig/people/' + f)); return Object.keys(window.models).length; };
window.setup = function (list) {
  for (const p of people) { scene.remove(p.root); if (p.man) scene.remove(p.man); } people = [];
  for (const o of list) {
    const src = o.file ? window.models[o.file] : window.base[o.sex];
    const root = SkeletonUtils.clone(src.scene); scene.add(root); root.position.set(o.x, 0, o.z || 0); root.rotation.y = o.ry || 0; if (o.scale) root.scale.setScalar(o.scale);
    let body = null; root.traverse(m => { if (m.isMesh) { m.castShadow = true; m.frustumCulled = false; if (m.isSkinnedMesh && /superhero/i.test(m.material.name)) body = m; } });
    if (!o.file && o.dress !== false) dress(body, o);
    if (o.file && clips[o.clip]) {   // a library action on a modular character: an invisible mannequin plays it
      const rot = root.rotation.y, pos = root.position.clone(); root.rotation.y = 0; root.position.set(0, 0, 0);
      const man = SkeletonUtils.clone(window.mannequin.scene); man.traverse(m => { if (m.isMesh) m.visible = false; }); scene.add(man);
      const rt = new Retarget(root, man); root.rotation.y = rot; root.position.copy(pos);
      const mixer = new THREE.AnimationMixer(man); mixer.clipAction(clips[o.clip]).play();
      people.push({ root, mixer, o, rt, man }); continue;
    }
    const mixer = new THREE.AnimationMixer(root); const clip = o.file ? src.animations.find(a => a.name === o.clip || a.name.endsWith('|' + o.clip)) || src.animations[0] : clips[o.clip];
    mixer.clipAction(clip).play();
    people.push({ root, mixer, o });
  }
  window.people = people; return people.length;
};
window.renderFrame = function (t, cam) {
  for (const p of people) {
    p.mixer.setTime(t + (p.o.offset || 0));
    if (p.rt) {   // pose in place at the origin, then put the person back where they stand
      const rot = p.root.rotation.y, pos = p.root.position.clone(); p.root.rotation.y = 0; p.root.position.set(0, 0, 0); p.root.updateMatrixWorld(true);
      p.rt.apply(); p.root.rotation.y = rot; p.root.position.copy(pos);
    }
  }
  camera.position.set(...cam.pos); camera.lookAt(...cam.at); renderer.render(scene, camera);
};
window.frameData = () => renderer.domElement.toDataURL('image/jpeg', .92).split(',')[1];
