/*
 * Астра — вращаемый 3D-просмотр выбранного образа в онбординге.
 *
 * Модуль грузится лениво из onboarding.js только при первом запуске.
 * Слушает astra:preview-request ({ active, model }) и astra:preview-command,
 * отвечает событиями astra:preview-status ({ status, model }).
 *
 * Модель стоит на месте и плавно дышит Idle.vrma, а пользователь крутит её
 * перетаскиванием (мышь/палец), стрелками или сбрасывает ракурс кнопкой.
 */
import * as THREE from 'three';
import { GLTFLoader } from '/vendor/three/examples/jsm/loaders/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils } from '/vendor/three-vrm/three-vrm.module.js';
import {
  VRMAnimationLoaderPlugin,
  createVRMAnimationClip,
} from '/vendor/three-vrm-animation/three-vrm-animation.module.min.js';

(() => {
  'use strict';

  const canvas = document.getElementById('onboardingPreviewCanvas');
  const stage = document.getElementById('onboardingPreviewStage');
  if (!canvas || !stage) return;

  const MODELS = {
    astra: { url: '/assets/astra.vrm', animSet: 'astra' },
    astra2: { url: '/assets/astra-2.vrm', animSet: 'astra2' },
    astra3: { url: '/assets/astra-3.vrm', animSet: 'astra' },
    astra4: { url: '/assets/astra-4.vrm', animSet: 'astra2' },
    astra5: { url: '/assets/astra-5.vrm', animSet: 'astra2' },
  };

  const FALLBACK_POSE = {
    leftUpperArm: [0, -0.120, 1.360],
    rightUpperArm: [0, 0.110, -1.350],
    leftLowerArm: [0, -0.420, -0.050],
    rightLowerArm: [0, 0.420, 0.050],
    leftUpperLeg: [0, 0, -0.028],
    rightUpperLeg: [0, 0, 0.028],
  };

  // В Idle-клипах руки у всех образов вынесены вперёд. В просмотре держим
  // их в спокойной стойке у корпуса (как на витрине), оставляя дыхание и
  // остальную анимацию Idle_1 (корпус, голова, ноги, кисти) активными.
  const ARM_BONES = ['leftUpperArm', 'rightUpperArm', 'leftLowerArm', 'rightLowerArm'];
  const ARM_STANCE = {
    leftUpperArm: [0, 0, 1.32],
    rightUpperArm: [0, 0, -1.32],
    leftLowerArm: [0, 0, 0],
    rightLowerArm: [0, 0, 0],
  };
  const _armEuler = new THREE.Euler();
  const _armPoseQ = new THREE.Quaternion();
  function captureArmRest(vrm) {
    const rest = {};
    const humanoid = vrm && vrm.humanoid;
    if (!humanoid || typeof humanoid.getNormalizedBoneNode !== 'function') return rest;
    for (const name of ARM_BONES) {
      const bone = humanoid.getNormalizedBoneNode(name);
      if (bone) rest[name] = bone.quaternion.clone();
    }
    return rest;
  }
  function applyArmPose(vrm, armRest) {
    const humanoid = vrm && vrm.humanoid;
    if (!humanoid || typeof humanoid.getNormalizedBoneNode !== 'function' || !armRest) return;
    for (const name of ARM_BONES) {
      const rest = armRest[name];
      const rot = ARM_STANCE[name];
      const bone = humanoid.getNormalizedBoneNode(name);
      if (!bone || !rest || !rot) continue;
      _armEuler.set(rot[0], rot[1], rot[2], 'XYZ');
      _armPoseQ.setFromEuler(_armEuler);
      bone.quaternion.copy(rest).multiply(_armPoseQ);
    }
  }

  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  let reduced = motionQuery.matches;
  const PITCH_MIN = -0.16;
  const PITCH_MAX = 0.38;
  const PITCH_BASE = 0.012;

  let renderer = null;
  let scene = null;
  let camera = null;
  let pivot = null;
  let rendererFailed = false;
  let resizeObserver = null;
  let resizeRaf = 0;

  let current = null;
  let active = false;
  let wantedModel = 'none';
  let loadingModel = '';
  let loadToken = 0;
  let raf = 0;
  let lastTs = 0;
  let needsRender = true;

  let yaw = 0;
  let pitch = PITCH_BASE;
  let drag = null;

  const loader = new GLTFLoader();
  loader.register((parser) => new VRMLoaderPlugin(parser));
  const animLoader = new GLTFLoader();
  animLoader.register((parser) => new VRMAnimationLoaderPlugin(parser));
  const animSources = new Map();

  function emit(status, model, extra) {
    try {
      window.dispatchEvent(new CustomEvent('astra:preview-status', {
        detail: Object.assign({ status, model }, extra || {}),
      }));
    } catch (e) { /* ignore */ }
  }

  function disposeVrmScene(vrm) {
    if (!vrm || !vrm.scene) return;
    try {
      if (typeof VRMUtils.deepDispose === 'function') VRMUtils.deepDispose(vrm.scene);
    } catch (e) { /* ignore */ }
  }

  function disposeCurrent() {
    if (current) {
      if (current.mixer) {
        try {
          current.mixer.stopAllAction();
          const rootNode = current.mixer.getRoot();
          if (rootNode) current.mixer.uncacheRoot(rootNode);
        } catch (e) { /* ignore */ }
      }
      if (pivot && current.vrm && current.vrm.scene) {
        try { pivot.remove(current.vrm.scene); } catch (e) { /* ignore */ }
      }
      disposeVrmScene(current.vrm);
      current = null;
    }
    if (pivot) {
      while (pivot.children.length) pivot.remove(pivot.children[0]);
      pivot.rotation.y = 0;
    }
  }

  function cancelLoop() {
    if (raf) {
      cancelAnimationFrame(raf);
      raf = 0;
    }
  }

  function stopPreview() {
    active = false;
    wantedModel = 'none';
    loadingModel = '';
    loadToken += 1;
    cancelLoop();
    disposeCurrent();
    yaw = 0;
    pitch = PITCH_BASE;
  }

  function ensureRenderer() {
    if (renderer) return true;
    if (rendererFailed) return false;
    try {
      renderer = new THREE.WebGLRenderer({
        canvas,
        alpha: true,
        antialias: true,
        premultipliedAlpha: true,
        powerPreference: 'low-power',
      });
    } catch (e) {
      rendererFailed = true;
      console.warn('[onboarding-preview] WebGL недоступен', e);
      return false;
    }
    renderer.setClearColor(0x000000, 0);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    if ('outputColorSpace' in renderer) renderer.outputColorSpace = THREE.SRGBColorSpace;

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(30, 1, 0.05, 40);

    const hemi = new THREE.HemisphereLight(0xffffff, 0x353a55, 1.34);
    scene.add(hemi);
    const key = new THREE.DirectionalLight(0xffffff, 1.72);
    key.position.set(1.8, 2.9, 3.4);
    scene.add(key);
    const fill = new THREE.DirectionalLight(0xffe2c4, 0.28);
    fill.position.set(-2.2, 1.5, 2.2);
    scene.add(fill);
    const rim = new THREE.DirectionalLight(0xa7bbff, 0.95);
    rim.position.set(-2.3, 2.0, -2.0);
    scene.add(rim);

    pivot = new THREE.Group();
    scene.add(pivot);

    if (typeof ResizeObserver === 'function') {
      resizeObserver = new ResizeObserver(scheduleResize);
      resizeObserver.observe(stage);
    }
    return true;
  }

  function loadAnimSource(animSet) {
    if (!animSources.has(animSet)) {
      const url = `/assets/animations/${animSet}/Idle_1.vrma?v=2`;
      const pending = animLoader.loadAsync(url).then((gltf) => {
        const vrmAnim = gltf.userData && gltf.userData.vrmAnimations && gltf.userData.vrmAnimations[0];
        if (!vrmAnim) throw new Error('В файле нет VRM-анимации');
        return vrmAnim;
      }).catch((err) => {
        animSources.delete(animSet);
        throw err;
      });
      animSources.set(animSet, pending);
    }
    return animSources.get(animSet);
  }

  function applyFallbackPose(vrm) {
    const humanoid = vrm && vrm.humanoid;
    if (!humanoid || typeof humanoid.getNormalizedBoneNode !== 'function') return;
    const e = new THREE.Euler();
    const q = new THREE.Quaternion();
    for (const [name, [x, y, z]] of Object.entries(FALLBACK_POSE)) {
      const bone = humanoid.getNormalizedBoneNode(name);
      if (!bone) continue;
      if (!bone.userData.__obRestQuat) bone.userData.__obRestQuat = bone.quaternion.clone();
      e.set(x, y, z, 'XYZ');
      q.setFromEuler(e);
      bone.quaternion.copy(bone.userData.__obRestQuat).multiply(q);
    }
    if (typeof vrm.update === 'function') vrm.update(0);
    vrm.scene.updateMatrixWorld(true);
  }

  function measureModel(vrm) {
    const humanoid = vrm && vrm.humanoid;
    const getBone = (name) => {
      if (!humanoid) return null;
      return (typeof humanoid.getNormalizedBoneNode === 'function' && humanoid.getNormalizedBoneNode(name))
        || (typeof humanoid.getRawBoneNode === 'function' && humanoid.getRawBoneNode(name))
        || null;
    };
    const specs = [
      ['leftFoot', 0.045],
      ['rightFoot', 0.045],
      ['head', 0.16],
      ['hips', 0.13],
      ['leftHand', 0.09],
      ['rightHand', 0.09],
      ['leftLowerLeg', 0.06],
      ['rightLowerLeg', 0.06],
      ['leftUpperArm', 0.06],
      ['rightUpperArm', 0.06],
    ];
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    const v = new THREE.Vector3();
    let found = 0;
    for (const [name, pad] of specs) {
      const bone = getBone(name);
      if (!bone) continue;
      bone.getWorldPosition(v);
      if (!Number.isFinite(v.x) || !Number.isFinite(v.y) || !Number.isFinite(v.z)) continue;
      found += 1;
      minX = Math.min(minX, v.x - pad);
      maxX = Math.max(maxX, v.x + pad);
      minY = Math.min(minY, v.y - pad);
      maxY = Math.max(maxY, v.y + pad);
      minZ = Math.min(minZ, v.z - pad);
      maxZ = Math.max(maxZ, v.z + pad);
    }
    if (!found) {
      return {
        height: 1.58,
        width: 0.62,
        depth: 0.42,
        center: new THREE.Vector3(0, 0.79, 0),
      };
    }
    const height = clamp(maxY - minY, 1.15, 2.05);
    const width = clamp(maxX - minX, 0.34, 1.35);
    const depth = clamp(maxZ - minZ, 0.28, 0.95);
    return {
      height,
      width,
      depth,
      center: new THREE.Vector3((minX + maxX) * 0.5, (minY + maxY) * 0.5, (minZ + maxZ) * 0.5),
    };
  }

  function updateCamera() {
    if (!camera || !current) return;
    const m = current.measure;
    const halfFovTan = Math.tan(THREE.MathUtils.degToRad(camera.fov * 0.5));
    const aspect = Math.max(0.35, camera.aspect || 1);
    const targetY = m.center.y - m.height * 0.022;
    const distHeight = (m.height * 0.5) / (halfFovTan * 0.80);
    const distWidth = (m.width * 0.5) / (halfFovTan * aspect * 0.72);
    const dist = clamp(Math.max(distHeight, distWidth) * 1.03, 1.8, 7.2);
    camera.position.set(
      0,
      targetY + Math.sin(pitch) * dist,
      Math.cos(pitch) * dist
    );
    camera.lookAt(0, targetY, 0);
    camera.updateMatrixWorld(true);
  }

  function updateSize() {
    if (!renderer || !camera) return false;
    const w = stage.clientWidth;
    const h = stage.clientHeight;
    if (w < 20 || h < 20) return false;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    return true;
  }

  function renderNow() {
    if (!renderer || !scene || !camera) return;
    renderer.render(scene, camera);
  }

  function tick(ts) {
    raf = 0;
    if (!active || !current) return;
    if (reduced) {
      if (!needsRender) return;
      needsRender = false;
      renderNow();
      return;
    }
    const dt = lastTs ? Math.min(0.05, Math.max(0, (ts - lastTs) / 1000)) : 0.016;
    lastTs = ts;
    if (current.mixer) {
      current.mixer.update(dt);
      applyArmPose(current.vrm, current.armRest);
    }
    // VRMA-дорожки двигают нормализованные кости; vrm.update() переносит
    // позу на основной скелет и обновляет lookAt/springbones.
    if (typeof current.vrm.update === 'function') current.vrm.update(dt);
    renderNow();
    raf = requestAnimationFrame(tick);
  }

  function requestRedraw() {
    if (!active || !current || !renderer) return;
    if (reduced) {
      needsRender = true;
      if (!raf) raf = requestAnimationFrame(tick);
      return;
    }
    if (!raf) {
      lastTs = 0;
      raf = requestAnimationFrame(tick);
    }
  }

  function scheduleResize() {
    if (resizeRaf) return;
    resizeRaf = requestAnimationFrame(() => {
      resizeRaf = 0;
      if (!renderer || !camera) return;
      if (!updateSize()) return;
      if (current) {
        updateCamera();
        requestRedraw();
      }
    });
  }

  function resetView() {
    yaw = 0;
    pitch = PITCH_BASE;
    if (pivot) pivot.rotation.y = yaw;
    if (current) {
      updateCamera();
      requestRedraw();
    }
  }

  function applyYawPitch() {
    if (pivot) pivot.rotation.y = yaw;
    updateCamera();
    requestRedraw();
  }

  async function setModel(model) {
    const meta = MODELS[model];
    if (!meta) {
      if (model !== 'none') emit('error', model, { message: 'Неизвестный образ' });
      stopPreview();
      return;
    }
    if (wantedModel === model && (active && (loadingModel === model || (current && current.model === model)))) {
      if (current) emit('ready', model);
      else emit('loading', model);
      return;
    }
    if (!ensureRenderer()) {
      emit('unavailable', model);
      return;
    }

    active = true;
    wantedModel = model;
    loadingModel = model;
    const token = ++loadToken;
    cancelLoop();
    emit('loading', model);

    try {
      const [gltf, vrmAnim] = await Promise.all([
        loader.loadAsync(meta.url),
        loadAnimSource(meta.animSet).catch((err) => {
          console.warn('[onboarding-preview] Idle-анимация не загрузилась', meta.animSet, err);
          return null;
        }),
      ]);
      if (token !== loadToken || !active || wantedModel !== model) {
        const stale = gltf && gltf.userData && (gltf.userData.vrm || gltf.userData.VRM);
        disposeVrmScene(stale);
        return;
      }
      const vrm = gltf.userData && (gltf.userData.vrm || gltf.userData.VRM);
      if (!vrm) throw new Error('VRM не найден в файле');

      disposeCurrent();
      try { VRMUtils.rotateVRM0(vrm); } catch (e) { /* ignore */ }
      vrm.scene.traverse((obj) => {
        if (!obj.isMesh) return;
        obj.frustumCulled = false;
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
        for (const m of mats) {
          if (m && m.transparent) m.depthWrite = false;
        }
      });

      const armRest = captureArmRest(vrm);
      let mixer = null;
      let action = null;
      if (vrmAnim) {
        try {
          mixer = new THREE.AnimationMixer(vrm.scene);
          const clip = createVRMAnimationClip(vrmAnim, vrm);
          action = mixer.clipAction(clip);
          action.setLoop(THREE.LoopRepeat, Infinity);
          action.play();
          // Сразу ставим позу бездействия (руки опущены), чтобы кадрировать
          // и показывать модель уже в естественной стойке, а не в T-позе.
          mixer.update(0.001);
          applyArmPose(vrm, armRest);
          if (typeof vrm.update === 'function') vrm.update(0.001);
        } catch (e) {
          console.warn('[onboarding-preview] Не удалось запустить Idle', e);
          mixer = null;
          action = null;
        }
      }
      if (!mixer) applyFallbackPose(vrm);

      vrm.scene.updateMatrixWorld(true);
      const measure = measureModel(vrm);
      vrm.scene.position.x -= measure.center.x;
      vrm.scene.position.z -= measure.center.z;
      vrm.scene.updateMatrixWorld(true);

      pivot.add(vrm.scene);
      current = { model, vrm, mixer, action, measure, armRest };
      yaw = 0;
      pitch = PITCH_BASE;
      pivot.rotation.y = yaw;

      if (!updateSize()) {
        await new Promise((resolve) => requestAnimationFrame(resolve));
        if (token !== loadToken || !active) return;
        updateSize();
      }
      updateCamera();
      needsRender = true;
      requestRedraw();

      requestAnimationFrame(() => {
        if (token !== loadToken || !active) return;
        emit('ready', model);
      });
    } catch (err) {
      if (token !== loadToken) return;
      console.warn('[onboarding-preview] Не удалось загрузить образ', model, err);
      loadingModel = '';
      cancelLoop();
      disposeCurrent();
      if (active && wantedModel === model) {
        emit('error', model, { message: String((err && err.message) || err) });
      }
    }
  }

  function handleRequest(detail) {
    const d = detail || {};
    if (!d.active) {
      stopPreview();
      return;
    }
    setModel(d.model || 'none');
  }

  /* ── управление вращением ─────────────────────────────────────────── */
  stage.addEventListener('pointerdown', (event) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    if (event.target && event.target.closest && event.target.closest('button')) return;
    if (!active || !current) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
    try { stage.setPointerCapture(event.pointerId); } catch (e) { /* ignore */ }
    stage.classList.add('is-dragging');
    event.preventDefault();
  });

  stage.addEventListener('pointermove', (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    drag.x = event.clientX;
    drag.y = event.clientY;
    yaw += dx * 0.011;
    pitch = clamp(pitch - dy * 0.006, PITCH_MIN, PITCH_MAX);
    applyYawPitch();
  });

  function endDrag(event) {
    if (!drag) return;
    if (event && event.pointerId !== undefined && event.pointerId !== drag.id) return;
    const id = drag.id;
    drag = null;
    stage.classList.remove('is-dragging');
    try {
      if (typeof stage.hasPointerCapture === 'function' && stage.hasPointerCapture(id)) {
        stage.releasePointerCapture(id);
      }
    } catch (e) { /* ignore */ }
  }
  stage.addEventListener('pointerup', endDrag);
  stage.addEventListener('pointercancel', endDrag);
  stage.addEventListener('lostpointercapture', endDrag);

  stage.addEventListener('dblclick', (event) => {
    if (event.target && event.target.closest && event.target.closest('button')) return;
    if (!active || !current) return;
    event.preventDefault();
    resetView();
  });

  stage.addEventListener('keydown', (event) => {
    if (!active || !current) return;
    const step = 0.20;
    let handled = true;
    switch (event.key) {
      case 'ArrowLeft':
        yaw -= step;
        break;
      case 'ArrowRight':
        yaw += step;
        break;
      case 'ArrowUp':
        pitch = clamp(pitch + 0.075, PITCH_MIN, PITCH_MAX);
        break;
      case 'ArrowDown':
        pitch = clamp(pitch - 0.075, PITCH_MIN, PITCH_MAX);
        break;
      case 'Home':
        resetView();
        break;
      default:
        handled = false;
    }
    if (!handled) return;
    event.preventDefault();
    if (event.key !== 'Home') applyYawPitch();
  });

  window.addEventListener('astra:preview-request', (event) => {
    handleRequest(event.detail);
  });

  window.addEventListener('astra:preview-command', (event) => {
    const d = event.detail || {};
    if (d.action === 'reset') resetView();
  });

  if (typeof motionQuery.addEventListener === 'function') {
    motionQuery.addEventListener('change', () => {
      reduced = motionQuery.matches;
      if (!active || !current) return;
      cancelLoop();
      lastTs = 0;
      if (reduced) {
        needsRender = true;
        requestRedraw();
      } else {
        requestRedraw();
      }
    });
  }

  // Модуль мог загрузиться уже после того, как онбординг запросил образ.
  const pending = window.__astraPreviewRequest;
  if (pending && pending.active && pending.model && pending.model !== 'none') {
    handleRequest(pending);
  }
})();
