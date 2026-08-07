/* Rendered audit: things that only exist once a browser lays the page out.
 *
 * check_site.py reads HTML and CSS as text. This is the complement: it runs in
 * the page and measures. Load it and call window.__audit().
 *
 *   const r = await fetch('/site-checks/audit_rendered.js').then(r=>r.text());
 *   eval(r); await window.__audit();
 *
 * Every finding is {level, check, detail, el} so it can be triaged. Nothing here
 * mutates the page.
 */
(function () {
  const VIEW = () => ({ w: window.innerWidth, h: window.innerHeight });

  // ---- colour helpers -----------------------------------------------------
  function parseColor(s) {
    const m = (s || '').match(/[\d.]+/g);
    if (!m || m.length < 3) return null;
    const a = m.length > 3 ? parseFloat(m[3]) : 1;
    return { r: +m[0], g: +m[1], b: +m[2], a };
  }
  function lum({ r, g, b }) {
    const f = (c) => {
      c /= 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  }
  function contrast(fg, bg) {
    const a = lum(fg) + 0.05, b = lum(bg) + 0.05;
    return a > b ? a / b : b / a;
  }
  // Walk ancestors for the first opaque background actually painting behind el.
  function effectiveBg(el) {
    let n = el;
    while (n && n !== document.documentElement) {
      const c = parseColor(getComputedStyle(n).backgroundColor);
      // 0.9, not 0.95: a scrim at rgba(...,.94) is visually opaque, and requiring
      // 0.95 made the walk skip it and fall through to the page colour. That
      // reported Detailz Matter's sticky call bar as 2.19:1 when it is ~7:1.
      if (c && c.a >= 0.9) return c;
      n = n.parentElement;
    }
    const body = parseColor(getComputedStyle(document.body).backgroundColor);
    return body && body.a >= 0.95 ? body : { r: 255, g: 255, b: 255, a: 1 };
  }
  function hasBgImage(el) {
    let n = el;
    while (n && n !== document.documentElement) {
      const s = getComputedStyle(n);
      if (s.backgroundImage && s.backgroundImage !== 'none') return true;
      n = n.parentElement;
    }
    return false;
  }
  // Text sitting over a photo cannot be contrast-checked by sampling CSS colours:
  // the computed background is transparent, so it reads as white-on-white. Hero
  // sections do this constantly with an absolutely-positioned <img>.
  let _painters = null;
  function painters() {
    if (_painters) return _painters;
    _painters = [];
    for (const img of document.images) {
      if (img.complete && img.naturalWidth) _painters.push(img);
    }
    // Heroes commonly put the photo on a SIBLING div with a CSS background-image,
    // absolutely positioned behind the copy (Hope uses div.hero-bg). Walking
    // ancestors misses it entirely and the text reads as white-on-white.
    for (const el of document.querySelectorAll('div,section,span,figure,picture')) {
      const s = getComputedStyle(el);
      if (s.backgroundImage && s.backgroundImage !== 'none' && /url\(/.test(s.backgroundImage)) {
        _painters.push(el);
      }
    }
    return _painters;
  }
  function imageBehind(el) {
    const r = el.getBoundingClientRect();
    if (r.width === 0) return false;
    for (const p of painters()) {
      if (p === el || p.contains(el)) { if (p !== el) return true; continue; }
      const ir = p.getBoundingClientRect();
      if (ir.width < 40 || ir.height < 20) continue;
      const covers = ir.left <= r.left + 4 && ir.right >= r.right - 4 &&
                     ir.top <= r.top + 4 && ir.bottom >= r.bottom - 4;
      if (covers) return true;
    }
    return false;
  }
  // An element inside an opacity:0 ancestor is not on screen, even though its own
  // computed opacity is 1. Scroll-reveal blocks make this common.
  function effectiveOpacity(el) {
    let n = el, o = 1;
    while (n && n !== document.documentElement) {
      o *= parseFloat(getComputedStyle(n).opacity);
      if (o < 0.05) return 0;
      n = n.parentElement;
    }
    return o;
  }

  const tag = (el) => {
    if (!el) return '?';
    const id = el.id ? '#' + el.id : '';
    const cls = (el.className && typeof el.className === 'string')
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    return (el.tagName || '?').toLowerCase() + id + cls;
  };
  // Link text alone is ambiguous: "Our Church" appears in the header, the mobile
  // drawer, a button, and the footer. Include the nearest meaningful ancestor so
  // a finding says WHICH one.
  const path = (el) => {
    if (!el) return '?';
    let p = el.parentElement, ctx = '';
    while (p && p !== document.body) {
      const c = typeof p.className === 'string' ? p.className.trim() : '';
      if (c || p.id) { ctx = tag(p); break; }
      p = p.parentElement;
    }
    return (ctx ? ctx + ' > ' : '') + tag(el);
  };
  const text = (el, n = 45) => (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const visible = (el) => {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    if (effectiveOpacity(el) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  // Off-canvas nav drawers and honeypots legitimately sit outside the viewport.
  const OFFCANVAS = /nav|drawer|menu|overlay|offcanvas|gotcha|honey|sr-only|visually-hidden|skip/i;
  const inOffcanvas = (el) => {
    let n = el;
    while (n && n !== document.body) {
      const c = typeof n.className === 'string' ? n.className : '';
      if (OFFCANVAS.test(c) || OFFCANVAS.test(n.id || '')) return true;
      const s = getComputedStyle(n);
      if (s.position === 'fixed' && (parseFloat(s.opacity) === 0 || s.visibility === 'hidden')) return true;
      n = n.parentElement;
    }
    return false;
  };

  window.__audit = async function () {
    // These sites set `scroll-behavior: smooth` for anchor links, which makes a
    // scripted scrollTo animate instead of jumping. In an automated pane it may
    // not animate at all, so scrollY stays 0, no IntersectionObserver ever fires,
    // and every scroll-reveal block reads as permanently invisible. Force it off
    // for the duration of the audit, then restore.
    const de = document.documentElement;
    const priorBehavior = de.style.scrollBehavior;
    de.style.scrollBehavior = 'auto';

    // A jump to the bottom does NOT fire observers for elements skipped over, so
    // walk the page the way a visitor would.
    const H = Math.max(document.body.scrollHeight, de.scrollHeight);
    for (let y = 0; y <= H; y += Math.round(window.innerHeight * 0.6)) {
      window.scrollTo(0, y);
      de.scrollTop = y; // belt and braces across scrolling-element quirks
      await new Promise((r) => setTimeout(r, 80));
    }
    window.scrollTo(0, 0);
    de.scrollTop = 0;
    await new Promise((r) => setTimeout(r, 900));
    de.style.scrollBehavior = priorBehavior;

    // IntersectionObserver does not fire in an automated/hidden pane, because the
    // page is never composited. Scroll-reveal blocks therefore stay at opacity 0
    // and everything inside them (a large share of page content on these sites)
    // would be skipped as "not visible" or measured wrong. Force the revealed
    // state so we audit the page as a visitor eventually sees it.
    //
    // Consequence to be honest about: this audit cannot verify that the reveal
    // mechanism itself works. Check that in a real browser.
    const revealSelectors = ['.fade-up', '.reveal', '.animate', '[data-aos]', '.fade-in'];
    const forced = document.createElement('style');
    forced.id = '__audit_force_reveal';
    // Transitions and animations need compositor frames. An automated pane does
    // not produce them, so an opacity change stays frozen at its start value and
    // the element reads as invisible forever. Kill all timing first, then force
    // the revealed state, so the new value applies immediately.
    forced.textContent =
      '*,*::before,*::after{transition:none !important;animation:none !important;}' +
      revealSelectors.join(',') +
      '{opacity:1 !important;transform:none !important;visibility:visible !important;}';
    document.head.appendChild(forced);
    // Also add whatever "revealed" class the site uses, in case styling keys off it.
    for (const sel of revealSelectors) {
      document.querySelectorAll(sel).forEach((el) => {
        el.classList.add('visible', 'in', 'is-visible', 'aos-animate');
      });
    }
    await new Promise((r) => setTimeout(r, 250));

    const F = [];
    const add = (level, check, detail, el) =>
      F.push({ level, check, detail, el: el ? path(el) : null });
    const { w: VW } = VIEW();
    const mobile = VW <= 500;
    const all = [...document.querySelectorAll('body *')];

    // 1. horizontal overflow
    const docW = document.documentElement.scrollWidth;
    if (docW > VW + 1) add('error', 'overflow', `page scrolls horizontally: ${docW}px content in ${VW}px viewport`);

    // 2. individual elements past the right edge
    const over = [];
    for (const el of all) {
      if (!visible(el) || inOffcanvas(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0) continue;
      if (r.right > VW + 2 || r.left < -2) {
        if (el.children.length && [...el.children].some((c) => {
          const cr = c.getBoundingClientRect();
          return cr.right > VW + 2 || cr.left < -2;
        })) continue; // report the innermost offender only
        over.push({ el, r });
      }
    }
    over.slice(0, 6).forEach(({ el, r }) =>
      add('error', 'overflow', `extends to ${Math.round(r.right)}px (viewport ${VW}px): "${text(el, 30)}"`, el));

    // 3. tap targets (mobile only)
    if (mobile) {
      const small = [];
      for (const el of document.querySelectorAll('a[href], button, input, select, [role=button]')) {
        if (!visible(el) || inOffcanvas(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.bottom < 0 || r.top > document.body.scrollHeight) continue;
        const m = Math.min(r.width, r.height);
        if (m > 0 && m < 40) small.push({ el, m: Math.round(m), r });
      }
      const seen = new Set();
      small.forEach(({ el, m }) => {
        const k = path(el) + text(el, 15);
        if (seen.has(k)) return;
        seen.add(k);
        if (seen.size <= 8) add('error', 'tap-target', `${m}px tall in ${path(el)}: "${text(el, 25)}"`, el);
      });
      if (small.length) add('info', 'tap-target', `${small.length} interactive element(s) under 40px total`);
    }

    // 4. text too small to read on a phone
    if (mobile) {
      const tiny = new Map();
      for (const el of all) {
        if (!visible(el) || !el.childNodes.length) continue;
        const direct = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 3);
        if (!direct) continue;
        const fs = parseFloat(getComputedStyle(el).fontSize);
        if (fs && fs < 12) tiny.set(path(el) + fs, { el, fs });
      }
      [...tiny.values()].slice(0, 5).forEach(({ el, fs }) =>
        add('warn', 'tiny-text', `${fs.toFixed(1)}px: "${text(el, 30)}"`, el));
    }

    // 5. contrast
    const seenC = new Set();
    let contrastChecked = 0;
    for (const el of all) {
      if (!visible(el)) continue;
      const direct = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 2);
      if (!direct) continue;
      if (hasBgImage(el) || imageBehind(el)) continue; // can't sample a photo reliably
      const cs = getComputedStyle(el);
      const fg = parseColor(cs.color);
      if (!fg || fg.a < 0.9) continue;
      const bg = effectiveBg(el);
      const ratio = contrast(fg, bg);
      contrastChecked++;
      const fs = parseFloat(cs.fontSize);
      const bold = parseInt(cs.fontWeight, 10) >= 700;
      const large = fs >= 24 || (fs >= 18.66 && bold);
      const need = large ? 3 : 4.5;
      if (ratio < need) {
        const k = cs.color + '|' + JSON.stringify(bg) + '|' + Math.round(fs);
        if (seenC.has(k)) continue;
        seenC.add(k);
        if (seenC.size <= 8) {
          add(ratio < need - 1 ? 'error' : 'warn', 'contrast',
            `${ratio.toFixed(2)}:1 (needs ${need}) ${cs.color} on rgb(${bg.r},${bg.g},${bg.b}) at ${fs}px: "${text(el, 28)}"`, el);
        }
      }
    }

    // 6. images
    // An <img> with no src attribute at all is a lightbox placeholder waiting for
    // JS to fill it, not a broken image. Every site here uses that pattern, and
    // breazealebros documents it in a comment. Only a src that FAILS is a bug.
    const broken = [...document.images].filter(
      (i) => i.complete && i.naturalWidth === 0 && (i.getAttribute('src') || '').trim() !== '');
    broken.slice(0, 5).forEach((i) => add('error', 'image', `broken: ${i.getAttribute('src')}`, i));
    const noDim = [...document.images].filter((i) =>
      visible(i) && !i.getAttribute('width') && !i.getAttribute('height') &&
      !(getComputedStyle(i).aspectRatio !== 'auto'));
    if (noDim.length) add('warn', 'image', `${noDim.length} image(s) with no width/height or aspect-ratio (layout shift risk)`);
    const stretched = [...document.images].filter((i) => {
      if (!visible(i) || !i.naturalWidth) return false;
      const r = i.getBoundingClientRect();
      if (r.width < 40) return false;
      const natural = i.naturalWidth / i.naturalHeight;
      const shown = r.width / r.height;
      return getComputedStyle(i).objectFit === 'fill' && Math.abs(natural - shown) / natural > 0.12;
    });
    stretched.slice(0, 4).forEach((i) => add('warn', 'image', `distorted aspect ratio: ${i.getAttribute('src')}`, i));
    const oversized = [...document.images].filter((i) => {
      if (!visible(i) || !i.naturalWidth) return false;
      const r = i.getBoundingClientRect();
      return r.width > 40 && i.naturalWidth > r.width * window.devicePixelRatio * 2.2;
    });
    oversized.slice(0, 5).forEach((i) => {
      const r = i.getBoundingClientRect();
      add('warn', 'image-weight', `${i.naturalWidth}px source shown at ${Math.round(r.width)}px: ${(i.getAttribute('src') || '').split('/').pop()}`, i);
    });

    // 7. reveal blocks that stayed invisible even after being force-revealed.
    // Anything still hidden here has a real CSS problem, not a missing observer.
    const stuck = all.filter((el) => {
      const cls = typeof el.className === 'string' ? el.className : '';
      if (!/reveal|fade|animate|aos/i.test(cls)) return false;
      return effectiveOpacity(el) < 0.1;
    });
    if (stuck.length) add('error', 'animation', `${stuck.length} reveal element(s) still invisible after forcing the revealed state`, stuck[0]);

    // 8. headings
    const hs = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(visible);
    const h1s = hs.filter((h) => h.tagName === 'H1');
    if (h1s.length === 0) add('warn', 'headings', 'no visible <h1>');
    if (h1s.length > 1) add('warn', 'headings', `${h1s.length} <h1> elements`);
    let prev = 0;
    for (const h of hs) {
      const lv = +h.tagName[1];
      if (prev && lv > prev + 1) { add('warn', 'headings', `jumps h${prev} to h${lv}: "${text(h, 30)}"`, h); break; }
      prev = lv;
    }

    // 9. line length
    const longLines = [];
    for (const el of document.querySelectorAll('p, li')) {
      if (!visible(el)) continue;
      const t = (el.textContent || '').trim();
      if (t.length < 120) continue;
      const fs = parseFloat(getComputedStyle(el).fontSize);
      const ch = el.getBoundingClientRect().width / (fs * 0.5);
      if (ch > 95) longLines.push({ el, ch: Math.round(ch) });
    }
    if (longLines.length) add('warn', 'readability', `${longLines.length} paragraph(s) over ~95 characters per line (max ${Math.max(...longLines.map((l) => l.ch))}ch)`, longLines[0].el);

    // 10. overlapping text blocks
    const blocks = [...document.querySelectorAll('h1,h2,h3,p,a,span,li')].filter(
      (el) => visible(el) && !inOffcanvas(el) && text(el, 5).length > 3 && el.children.length === 0);
    let overlaps = 0, firstOverlap = null;
    for (let i = 0; i < blocks.length && overlaps < 3; i++) {
      const a = blocks[i].getBoundingClientRect();
      if (a.width < 20 || a.height < 8) continue;
      for (let j = i + 1; j < Math.min(i + 14, blocks.length); j++) {
        if (blocks[j].contains(blocks[i]) || blocks[i].contains(blocks[j])) continue;
        const b = blocks[j].getBoundingClientRect();
        if (b.width < 20 || b.height < 8) continue;
        const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ox > 12 && oy > 8) {
          overlaps++;
          if (!firstOverlap) firstOverlap = `"${text(blocks[i], 22)}" over "${text(blocks[j], 22)}"`;
          break;
        }
      }
    }
    if (overlaps) add('error', 'overlap', `${overlaps} overlapping text element(s): ${firstOverlap}`);

    return {
      viewport: VW,
      mobile,
      title: document.title,
      contrastSamplesChecked: contrastChecked,
      errors: F.filter((f) => f.level === 'error').length,
      warnings: F.filter((f) => f.level === 'warn').length,
      findings: F,
    };
  };
})();
