/* NAZORAT.KODX.UZ bosh sahifasi: 3D sahna, animatsiyalar, kirish oynasi, qorong'i rejim.
   Kutubxonasiz (~4 KB). Telefonda va "harakatni kamaytirish" yoqilganda og'ir effektlar o'chadi. */
(function () {
  const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
  const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const DESK = matchMedia('(min-width: 761px) and (pointer: fine)').matches;

  // --- qorong'i / yorug' rejim ---
  const tb = $('#theme');
  if (tb) tb.onclick = () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
    root.dataset.theme = dark ? 'light' : 'dark';
    try { localStorage.setItem('theme', root.dataset.theme); } catch (e) {}
  };

  // --- kirish oynasi: kompyuterda modal, telefonda sahifaning o'zida ---
  const lw = $('#kirish'), lg = $('#lg');
  const modal = () => getComputedStyle(lw).position === 'fixed';
  function openLogin(e) {
    if (e) e.preventDefault();
    if (modal()) { lw.classList.add('open'); setTimeout(() => lg.focus(), 30); }
    else { lw.scrollIntoView({ behavior: RM ? 'auto' : 'smooth', block: 'start' }); lg.focus({ preventScroll: true }); }
  }
  $$('[data-login]').forEach(a => a.addEventListener('click', openLogin));
  lw.addEventListener('click', e => { if (modal() && (e.target === lw || e.target.hasAttribute('data-close'))) lw.classList.remove('open'); });
  addEventListener('keydown', e => { if (e.key === 'Escape') lw.classList.remove('open'); });
  if (location.hash === '#kirish') openLogin();

  // --- ko'rinishga kirganda chiqish va raqamlarni sanash ---
  const count = el => {
    const to = +el.dataset.count || 0; if (RM || !to) return;
    const t0 = performance.now(), d = 1200;
    (function f(t) { const k = Math.min(1, (t - t0) / d); el.textContent = Math.round(to * (1 - Math.pow(1 - k, 3))) + (k === 1 ? '+' : '');
      if (k < 1) requestAnimationFrame(f); })(t0);
  };
  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver(es => es.forEach(e => {
      if (!e.isIntersecting) return; e.target.classList.add('in'); io.unobserve(e.target);
      e.target.querySelectorAll('[data-count]').forEach(count);
    }), { threshold: .15 });
    $$('.rv').forEach(el => io.observe(el));
  } else $$('.rv').forEach(el => el.classList.add('in'));
  $$('.stat b[data-count]').forEach(b => { if (+b.dataset.count) b.textContent = b.dataset.count + '+'; });

  // --- 3D sahna: sichqonchaga qarab burilish ---
  const rig = $('#rig'), scene = $('.scene');
  if (rig && DESK && !RM) {
    let tx = -18, ty = 8, cx = tx, cy = ty, raf = 0;
    const loop = () => { cx += (tx - cx) * .08; cy += (ty - cy) * .08;
      rig.style.setProperty('--ry', cx.toFixed(2) + 'deg'); rig.style.setProperty('--rx', cy.toFixed(2) + 'deg');
      raf = Math.abs(tx - cx) + Math.abs(ty - cy) > .05 ? requestAnimationFrame(loop) : 0; };
    addEventListener('mousemove', e => {
      const r = scene.getBoundingClientRect(), x = (e.clientX - r.left) / r.width - .5, y = (e.clientY - r.top) / r.height - .5;
      tx = -18 + x * 16; ty = 8 - y * 10; if (!raf) raf = requestAnimationFrame(loop);
    }, { passive: true });
  }

  // --- monitordagi jonli imtihon: taymer, savollar, natijalar ---
  const Q = [['O\'zbekiston poytaxti qaysi shahar?', ['Buxoro', 'Toshkent', 'Samarqand', 'Xiva'], 1],
             ['7 × 8 nechaga teng?', ['54', '48', '56', '64'], 2],
             ['Suvning formulasi qaysi?', ['H₂O', 'CO₂', 'O₂', 'NaCl'], 0]];
  let left = 24 * 60 + 18, qi = 0, step = 0;
  const clk = $('#clk'), prog = $('#prog'), ring = $('#ring'), bars = $$('#bars i');
  function show(i) {
    const [t, o] = Q[i]; $('#qt').textContent = t; $('#qn').textContent = 2 + i;
    $$('#qo .so').forEach((d, k) => { d.classList.remove('on'); d.querySelector('span').textContent = o[k]; });
    $$('.sdots i').forEach((d, k) => { d.className = k < i + 1 ? 'd' : k === i + 1 ? 'c' : ''; });
  }
  function tick() {
    left = Math.max(0, left - 1); if (clk) clk.textContent = String(Math.floor(left / 60)).padStart(2, '0') + ':' + String(left % 60).padStart(2, '0');
    if (RM) return;
    step++;
    if (step % 3 === 0) { const ok = $$('#qo .so')[Q[qi][2]]; if (ok) ok.classList.add('on'); }
    if (step % 3 === 2 && step > 2) { qi = (qi + 1) % Q.length; show(qi); }
    if (prog) prog.style.width = (38 + (step % 30) * 2) + '%';
  }
  if (clk) setInterval(() => { if (!document.hidden) tick(); }, 1000);
  function results() {
    if (ring) { let p = 0; const to = 87; const f = () => { p = Math.min(to, p + 3); ring.style.setProperty('--p', p); ring.dataset.v = p; if (p < to) requestAnimationFrame(f); };
      RM ? (ring.style.setProperty('--p', to), ring.dataset.v = to) : f(); }
    const h = [35, 60, 85, 100, 70, 45];
    const set = () => bars.forEach((b, i) => { b.style.height = (RM ? h[i] : Math.max(15, h[i] - 20 + Math.random() * 40)) + '%'; });
    set(); if (!RM) setInterval(() => { if (!document.hidden) set(); }, 2600);
  }
  setTimeout(results, 500);

  // --- fon: zarrachalar tarmog'i (faqat kompyuter, sahifa ko'rinib turganda) ---
  const cv = $('#fx');
  if (cv && DESK && !RM) {
    const ctx = cv.getContext('2d'); let W, H, P = [];
    const size = () => { const r = cv.getBoundingClientRect(); W = cv.width = r.width * devicePixelRatio; H = cv.height = r.height * devicePixelRatio;
      P = Array.from({ length: 46 }, () => ({ x: Math.random() * W, y: Math.random() * H, vx: (Math.random() - .5) * .35 * devicePixelRatio, vy: (Math.random() - .5) * .35 * devicePixelRatio })); };
    size(); addEventListener('resize', size);
    let vis = true; new IntersectionObserver(es => { vis = es[0].isIntersecting; }).observe(cv);
    (function draw() {
      if (vis && !document.hidden) {
        ctx.clearRect(0, 0, W, H); const L = 140 * devicePixelRatio;
        for (const p of P) { p.x += p.vx; p.y += p.vy; if (p.x < 0 || p.x > W) p.vx *= -1; if (p.y < 0 || p.y > H) p.vy *= -1; }
        for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) {
          const a = P[i], b = P[j], d = Math.hypot(a.x - b.x, a.y - b.y);
          if (d < L) { ctx.strokeStyle = 'rgba(79,110,255,' + (0.18 * (1 - d / L)) + ')'; ctx.lineWidth = devicePixelRatio; ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke(); } }
        ctx.fillStyle = 'rgba(124,58,237,.45)'; for (const p of P) { ctx.beginPath(); ctx.arc(p.x, p.y, 2 * devicePixelRatio, 0, 7); ctx.fill(); }
      }
      requestAnimationFrame(draw);
    })();
  }

  // --- telefonda pastki tugma, ketish oldidan bir martalik taklif ---
  const st = $('#stick'), hero = $('.hero');
  if (st && hero && 'IntersectionObserver' in window) new IntersectionObserver(es => { st.hidden = es[0].isIntersecting; }).observe(hero);
  const ex = $('#exit');
  if (ex) {
    let seen = false; try { seen = sessionStorage.getItem('exit') === '1'; } catch (e) {}
    const t0 = Date.now();
    const show = () => { if (seen || lw.classList.contains('open')) return; seen = true; try { sessionStorage.setItem('exit', '1'); } catch (e) {} ex.hidden = false; ex.querySelector('.btn').focus(); };
    document.addEventListener('mouseout', e => { if (!e.relatedTarget && e.clientY <= 0 && Date.now() - t0 > 8000 && DESK) show(); });
    ex.addEventListener('click', e => { if (e.target === ex || e.target.classList.contains('x')) ex.hidden = true; });
    addEventListener('keydown', e => { if (e.key === 'Escape') ex.hidden = true; });
    lg.addEventListener('focus', () => { seen = true; });  // login yozayotgan o'quvchiga xalaqit bermaydi
  }
})();
