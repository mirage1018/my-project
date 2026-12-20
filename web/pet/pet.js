/*
 * 迷迭香桌宠 · 独立版
 * 基于 PRTS 指针安装程序 1.1.5 的 ui/pet.js 改写：
 *   1. 模型改为从 assets.js 内嵌的 base64 读取，不再用 fetch，双击 file:// 即可运行；
 *   2. 行走面由安装程序的控件改为页面中的 .ledge 平台与视口底边；
 *   3. 去掉安装程序表单联动，其余状态机、物理参数与渲染流程保持一致
 *      （走速 30px/s、重力 800px/s²、动画混合 0.3s）。
 */
(async () => {
  // 小屏上桌宠会遮挡表单，直接不初始化；桌面端保持完整交互。
  if (window.matchMedia('(max-width: 640px)').matches) return;
  const stage = document.getElementById('petStage');
  const pet = document.getElementById('pet');
  const canvas = pet.querySelector('canvas');
  const errBox = document.getElementById('petErr');
  try {
    const assets = window.PET_ASSETS;
    if (!assets) throw Error('assets.js 未加载');

    const decode = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
    const atlasText = new TextDecoder().decode(decode(assets.atlasB64));
    const image = new Image();
    image.src = 'data:image/png;base64,' + assets.pngB64;
    await image.decode();

    const at = new spine.TextureAtlas(atlasText, () => new spine.canvas.CanvasTexture(image));
    const data = new spine.SkeletonBinary(new spine.AtlasAttachmentLoader(at)).readSkeletonData(decode(assets.skelB64));
    const sk = new spine.Skeleton(data);
    const renderer = new PetRenderer(canvas, image);
    const sd = new spine.AnimationStateData(data);
    sd.defaultMix = .3;
    const anim = new spine.AnimationState(sd);

    let current = '', lastInput = performance.now(), lockedUntil = 0,
      nextDecision = performance.now() + 2300, drag = null, falling = false, vy = 0,
      dir = -1, x = 0, y = 200, surface = null, last = performance.now(), surfaces = [];
    const W = 112, H = 130;
    let renderRatio = 0, pixels;
    pet.style.height = '170px';
    let fit, walkStarted = null, nextSitCheck = 3, sitRolls = [], seatBlend = 0;

    function change(name, force = false) {
      if (current === name && !force) return;
      if (name !== 'Move') walkStarted = null;
      current = name;
      anim.setAnimation(0, name, true);
    }
    function beginWalk(now) {
      change('Move', true); walkStarted = now; nextSitCheck = 3; sitRolls = [];
      nextDecision = Infinity; lockedUntil = 0;
    }
    // 走路 3~8 秒内每秒掷一次骰子，20% 概率坐下；满 9 秒必定坐下。
    function considerSit(now) {
      if (walkStarted === null) return;
      const elapsed = (now - walkStarted) / 1000;
      if (elapsed >= 9) {
        sitRolls.push({second: 9, forced: true});
        change('Sit'); nextDecision = now + 5000; return;
      }
      while (nextSitCheck <= 8 && elapsed >= nextSitCheck) {
        const roll = Math.random();
        sitRolls.push({second: nextSitCheck, roll});
        nextSitCheck++;
        if (roll < .2) { change('Sit'); nextDecision = now + 5000; return; }
      }
    }

    // 可行走面：地面 .ledge，以及显式标记 data-pet-perch 的“栖息点”顶边。
    // 桌宠独立于工作模式：同时扫描父页面与同源 iframe（数据处理模块）里的停靠点，
    // 切换模式时保留当前水平位置，无缝落到最近的新停靠面，而不是消失或悬空。
    function collectSurfaces(doc, offsetX, offsetY, out) {
      if (!doc) return;
      let nodes;
      try {
        nodes = doc.querySelectorAll('.ledge, [data-pet-perch]');
      } catch (err) {
        return;
      }
      for (const el of nodes) {
        if (el.closest('[hidden]')) continue;
        const view = doc.defaultView || window;
        const style = view.getComputedStyle ? view.getComputedStyle(el) : null;
        if (style && (style.display === 'none' || style.visibility === 'hidden')) continue;
        const r = el.getBoundingClientRect();
        if (r.width <= 0 && r.height <= 0) continue;
        out.push({
          el, left: offsetX + r.left, right: offsetX + r.right, y: offsetY + r.top
        });
      }
      let frames = [];
      try {
        frames = [...doc.querySelectorAll('iframe')];
      } catch (err) {
        frames = [];
      }
      for (const frame of frames) {
        const fr = frame.getBoundingClientRect();
        if (fr.width < 2 || fr.height < 2) continue;
        let childDoc = null;
        try {
          childDoc = frame.contentDocument;
        } catch (err) {
          childDoc = null;
        }
        if (childDoc) collectSurfaces(childDoc, offsetX + fr.left, offsetY + fr.top, out);
      }
    }

    function nearestSurface() {
      if (!surfaces.length) return null;
      let best = null, bestScore = Infinity;
      for (const s of surfaces) {
        const dx = x < s.left ? s.left - x : (x > s.right ? x - s.right : 0);
        const score = dx * 3 + Math.abs(s.y - y) * 0.35;
        if (score < bestScore) { bestScore = score; best = s; }
      }
      return best;
    }

    function measure() {
      const root = stage.getBoundingClientRect();
      const found = [];
      collectSurfaces(document, -root.left, -root.top, found);
      surfaces = found.filter(s => s.right - s.left > 35 && s.y > 24);
      if (surface && !drag) {
        const same = surfaces.find(s => s.el === surface.el && s.edge === surface.edge);
        if (same) {
          surface = same;
          y = surface.y;
        } else {
          // 模式切换后原来的停靠点被隐藏：落在当前位置最近的新停靠面上。
          const next = nearestSurface();
          surface = next;
          if (next) { y = next.y; falling = false; vy = 0; }
          else { falling = true; }
        }
      } else if (!surface && !drag && surfaces.length) {
        const next = nearestSurface();
        surface = next;
        if (next) y = next.y;
      }
      clamp();
    }
    function clamp() {
      x = Math.max(W / 2, Math.min(stage.clientWidth - W / 2, x));
      y = Math.max(0, Math.min(stage.clientHeight - 2, y));
    }

    // 所有动作共用一套缩放和脚底锚点，避免切换动作时模型跳动。
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const a of data.animations) {
      for (let i = 0; i < 20; i++) {
        sk.setToSetupPose();
        a.apply(sk, 0, a.duration * i / 19, false, [], 1, spine.MixBlend.replace, spine.MixDirection.mixIn);
        sk.updateWorldTransform();
        const o = new spine.Vector2(), z = new spine.Vector2();
        sk.getBounds(o, z, []);
        minX = Math.min(minX, o.x); maxX = Math.max(maxX, o.x + z.x);
        minY = Math.min(minY, o.y); maxY = Math.max(maxY, o.y + z.y);
      }
    }
    function resizeCanvas() {
      const ratio = Math.max(2, window.devicePixelRatio || 1);
      if (Math.abs(renderRatio - ratio) < .001) return;
      renderRatio = ratio;
      canvas.width = Math.round(W * ratio);
      canvas.height = Math.round(170 * ratio);
      const scale = Math.min(100 / (maxX - minX), (350 / 3) / (maxY - minY)) * ratio;
      fit = {scale, x: canvas.width / 2 - (minX + maxX) * scale / 2, y: canvas.height - (8 / 3) * ratio + minY * scale};
      pixels = new Uint8Array(canvas.width * canvas.height * 4);
    }
    resizeCanvas();
    sk.setToSetupPose();
    change('Relax');
    measure();
    surface = surfaces.find(s => s.el.id === 'shelf') || surfaces.at(-1) || null;
    if (surface) {
      x = (surface.left + surface.right) / 2;
      y = surface.y;
    }

    function activity() {
      lastInput = performance.now();
      if (current === 'Sleep') { change('Relax'); nextDecision = lastInput + 1800; }
    }
    window.addEventListener('pointermove', activity);
    window.addEventListener('pointerdown', activity);
    window.addEventListener('keydown', activity);
    window.addEventListener('wheel', activity, {passive: true});

    pet.onpointerdown = e => {
      if (e.button !== 0) return;
      e.preventDefault();
      activity();
      drag = {id: e.pointerId, px: e.clientX, py: e.clientY, x, y, moved: false, previousSurface: surface};
      surface = null; lockedUntil = 0;
      pet.setPointerCapture(e.pointerId);
      falling = false;
      change('Interact', true);
    };
    pet.onpointermove = e => {
      if (!drag) return;
      const dx = e.clientX - drag.px, dy = e.clientY - drag.py;
      if (Math.hypot(dx, dy) > 4) drag.moved = true;
      x = drag.x + dx; y = drag.y + dy;
      clamp();
    };
    function release(e) {
      if (!drag) return;
      const moved = drag.moved, previousSurface = drag.previousSurface;
      drag = null;
      if (pet.hasPointerCapture(e.pointerId)) pet.releasePointerCapture(e.pointerId);
      if (moved) {
        surface = null;
        measure();
        const near = surfaces.filter(s => x >= s.left && x <= s.right && Math.abs(s.y - y) < 18)
          .sort((a, b) => Math.abs(a.y - y) - Math.abs(b.y - y))[0];
        vy = 0; lockedUntil = 0;
        if (near) { surface = near; y = near.y; falling = false; beginWalk(performance.now()); }
        else { falling = true; change('Interact'); }
      } else {
        surface = previousSurface;
        falling = !surface;
        change('Interact', true);
        lockedUntil = performance.now() + 1300;
        nextDecision = lockedUntil + 400;
      }
    }
    pet.onpointerup = release;
    pet.onpointercancel = release;

    function choose(now) {
      if (surface) { dir = Math.random() < .5 ? -1 : 1; beginWalk(now); }
    }

    const ro = new ResizeObserver(measure);
    ro.observe(stage);
    // 滚动时重新计算栖息点位置；否则桌宠会停在旧的页面坐标上。
    window.addEventListener('scroll', measure, {passive: true});
    window.addEventListener('resize', measure);
    // 同源 iframe（数据处理模块）加载/切换后重新扫描停靠点；定时兜底，
    // 这样子页面里新出现的停靠点也能被桌宠发现，切换模式时无需刷新。
    document.querySelectorAll('iframe').forEach(fr => {
      fr.addEventListener('load', () => setTimeout(measure, 60));
    });
    window.addEventListener('pet:rescan', () => setTimeout(measure, 30));
    setInterval(measure, 600);

    function frame(now) {
      resizeCanvas();
      const dt = Math.min((now - last) / 1000, .05);
      last = now;
      if (!drag) {
        if (falling) {
          const old = y;
          vy = Math.min(1000, vy + 800 * dt);
          y += vy * dt;
          const hit = surfaces.filter(s => x >= s.left && x <= s.right && s.y >= old - 1 && s.y <= y)
            .sort((a, b) => a.y - b.y)[0];
          if (hit) {
            surface = hit; y = hit.y; falling = false; vy = 0;
            if (now - lastInput >= 10000) change('Sleep'); else beginWalk(now);
          }
        } else if (now - lastInput >= 10000) {
          change('Sleep');
        } else if (now >= lockedUntil) {
          if (now >= nextDecision) choose(now);
          if (current === 'Move') considerSit(now);
          if (current === 'Move' && surface) {
            x += dir * 30 * dt;
            const left = Math.max(W / 2, surface.left + 12), right = Math.min(stage.clientWidth - W / 2, surface.right - 12);
            if (left >= right) { x = (left + right) / 2; }
            else if (x <= left || x >= right) { x = Math.max(left, Math.min(right, x)); dir *= -1; }
          }
        }
      }
      clamp();
      pet.style.left = (x - W / 2) + 'px';
      pet.style.top = (y - H) + 'px';
      canvas.style.transform = dir < 0 ? 'scaleX(-1)' : 'none';
      anim.update(dt);
      anim.apply(sk);
      sk.updateWorldTransform();
      renderer.draw(sk, fit);

      // 站立用可见脚底，坐下用骨盆接触点，并在平台下方预留 40px 放垂下的腿。
      const gl = renderer.gl;
      gl.readPixels(0, 0, canvas.width, canvas.height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      let gap = 0;
      outer:
      for (let row = 0; row < canvas.height; row++) {
        for (let col = 0; col < canvas.width; col++) {
          if (pixels[(row * canvas.width + col) * 4 + 3] > 48) { gap = row; break outer; }
        }
      }
      const baseline = H * renderRatio;
      const standingY = fit.y + gap - (canvas.height - baseline);
      const hip = sk.findBone('F_Hip');
      const seated = current === 'Sit' && surface;
      seatBlend = Math.max(0, Math.min(1, seatBlend + (seated ? 1 : -1) * dt / .3));
      const pelvisContactY = hip.worldY - 5;
      const seatY = baseline + pelvisContactY * fit.scale, seatX = canvas.width / 2 - hip.worldX * fit.scale;
      renderer.draw(sk, {scale: fit.scale, x: fit.x * (1 - seatBlend) + seatX * seatBlend, y: standingY * (1 - seatBlend) + seatY * seatBlend});

      window.petState = {
        action: current, x, y, dir, mirrored: dir < 0, dragging: !!drag, falling,
        surface: surface ? {edge: surface.edge || null, tag: surface.el.tagName, id: surface.el.id, label: surface.el.textContent.trim().slice(0, 20), left: surface.left, right: surface.right, y: surface.y} : null,
        inside: x >= W / 2 && x <= stage.clientWidth - W / 2 && y >= 0 && y <= stage.clientHeight,
        walkSeconds: walkStarted === null ? null : (now - walkStarted) / 1000,
        sitRolls, seatBlend, seatAnchor: seated ? 'F_Hip' : 'feet', secondsIdle: (now - lastInput) / 1000
      };
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
    window.petReady = true;
  } catch (e) {
    window.petError = e.message;
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = '桌宠加载失败：' + e.message; }
    console.error(e);
  }
})();
