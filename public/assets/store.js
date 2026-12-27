/* Storefront: cart (localStorage), cart page, checkout, quote enquiry, PayFast hand-off. No third-party code. */
(() => {
  const KEY = 'cart_v1', DKEY = 'cart_discount';
  const rd = k => { try { return localStorage.getItem(k) || ''; } catch { return ''; } };
  const wr = (k, v) => { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch { /* private mode */ } };
  const load = () => {
    try { const v = JSON.parse(rd(KEY) || '[]'); return Array.isArray(v) ? v.filter(x => x && typeof x.id === 'string').slice(0, 30) : []; }
    catch { return []; }
  };
  const save = c => { wr(KEY, JSON.stringify(c)); badge(); };
  const money = c => 'R' + (c / 100).toFixed(2).replace(/\B(?=(\d{3})+\.)/g, ' ');
  const set = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null).map(k => k.nodeType ? k : document.createTextNode(String(k))));
  const $ = (s, r = document) => r.querySelector(s);
  const ICONS = { check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', back: '<path d="M19 12H5M11 6l-6 6 6 6"/>' };
  const iconHtml = n => '<svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true">' + ICONS[n] + '</svg>';
  const h = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') e.className = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
    }
    for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(String(k)));
    return e;
  };
  const post = async (url, body) => {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'shop' }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      const d = j.detail;
      throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map(x => (x.msg || '').replace(/^Value error, /, '')).join(' ') : 'Something went wrong');
    }
    return j;
  };
  function badge() {
    const n = load().reduce((a, x) => a + (x.qty || 1), 0);
    document.querySelectorAll('[data-cart-count]').forEach(e => { e.textContent = n ? String(n) : ''; e.hidden = !n; });
  }
  badge();

  // ---------- product page ----------
  document.addEventListener('click', e => {
    const t = e.target.closest('[data-add]');
    if (t) {
      const id = t.dataset.add, kind = t.dataset.kind, q = $('#qty');
      const qty = kind === 'physical' && q ? Math.max(1, parseInt(q.value, 10) || 1) : 1;
      const cart = load(), ex = cart.find(x => x.id === id);
      if (ex) ex.qty = kind === 'physical' ? Math.min(10, ex.qty + qty) : 1; else cart.push({ id, qty });
      save(cart);
      if (kind === 'service_fixed') { location.href = '/checkout'; return; }
      if (t.hasAttribute('data-quick')) { const o = t.innerHTML; t.innerHTML = iconHtml('check') + ' Added'; setTimeout(() => { t.innerHTML = o; }, 1600); return; }
      t.innerHTML = iconHtml('check') + ' Added';
      const v = $('#view-cart'); if (v) v.hidden = false;
    }
    const th = e.target.closest('[data-img]');
    if (th) { const im = $('#gal-main img'); if (im) im.src = th.dataset.img; }
  });

  const enq = $('#enquiry-form');
  if (enq) enq.addEventListener('submit', async ev => {
    ev.preventDefault();
    const st = $('#enquiry-status'), f = new FormData(enq);
    st.textContent = 'Sending…';
    try {
      await post('/api/store/enquiry', {
        product_id: enq.dataset.product || '', name: f.get('name'), email: f.get('email'), phone: f.get('phone') || '',
        message: f.get('message'), consent: !!f.get('consent'), website: f.get('website') || '',
      });
      enq.reset(); st.textContent = 'Thank you. I will reply by email soon.';
    } catch (err) { st.textContent = err.message; }
  });

  // ---------- header menu ----------
  const mb = $('#menu-btn'), cn = $('#cat-nav');
  if (mb && cn) mb.addEventListener('click', () => { const o = cn.classList.toggle('open'); mb.setAttribute('aria-expanded', String(o)); });

  // ---------- account forms (login, signup, forgot, reset, profile, password, delete) ----------
  document.querySelectorAll('form[data-auth]').forEach(f => f.addEventListener('submit', async ev => {
    ev.preventDefault();
    const msg = $('.form-msg', f), btn = $('button[type=submit]', f);
    msg.textContent = ''; msg.classList.remove('ok');
    if (!f.reportValidity()) return;
    if (f.dataset.confirm && !confirm(f.dataset.confirm)) return;
    const body = {};
    new FormData(f).forEach((v, k) => { body[k] = v; });
    if (f.elements.accept_terms) body.accept_terms = f.elements.accept_terms.checked;
    btn.disabled = true;
    try {
      const out = await post(f.dataset.auth, body);
      if (f.dataset.done) { msg.textContent = f.dataset.done; msg.classList.add('ok'); f.reset(); btn.disabled = false; return; }
      location.href = out.url || f.dataset.next || '/account';
    } catch (e) { msg.textContent = e.message; btn.disabled = false; }
  }));
  const lo = $('[data-logout]');
  if (lo) lo.addEventListener('click', async () => { try { await post('/api/shop/logout', {}); } catch { /* ignore */ } location.href = '/shop'; });

  // ---------- pricing call ----------
  async function price(shipping) {
    const cart = load();
    if (!cart.length) return null;
    const res = await post('/api/store/cart', { items: cart, discount: rd(DKEY), shipping: shipping || 'delivery' });
    // keep the local cart in step with what the server says is really available
    save(res.lines.map(l => ({ id: l.id, qty: l.qty })));
    if (rd(DKEY) && !res.discount_code) wr(DKEY, '');
    return res;
  }

  function totals(res, withShipping) {
    const rows = [h('div', {}, h('span', {}, 'Subtotal'), h('span', {}, money(res.subtotal_cents)))];
    if (res.discount_cents) rows.push(h('div', {}, h('span', {}, 'Discount (' + res.discount_code + ')'), h('span', {}, '−' + money(res.discount_cents))));
    if (withShipping && res.needs_shipping) rows.push(h('div', {}, h('span', {}, res.shipping_method === 'collect' ? 'Collection' : 'Delivery'), h('span', {}, money(res.shipping_cents))));
    if (!withShipping && res.needs_shipping) rows.push(h('div', {}, h('span', {}, 'Delivery'), h('span', { class: 'muted' }, 'at checkout')));
    rows.push(h('div', { class: 'grand' }, h('span', {}, 'Total'), h('span', {}, money(withShipping ? res.total_cents : res.total_cents - res.shipping_cents))));
    return h('div', { class: 'totals' }, rows);
  }

  // ---------- cart page ----------
  const root = $('#cart-root');
  if (root) {
    const draw = async () => {
      let res;
      try { res = await price(); } catch (e) { root.replaceChildren(h('p', { class: 'bad' }, e.message)); return; }
      if (!res || !res.lines.length) {
        root.replaceChildren(h('p', { class: 'muted' }, 'Your cart is empty. '), h('a', { class: 'btn dark', href: '/shop' }, 'Browse the shop'));
        return;
      }
      const lines = h('div', { class: 'cart-box' }, res.lines.map(l => h('div', { class: 'cart-line' },
        l.image ? h('img', { src: l.image, alt: '' }) : h('div', { class: 'ph' }),
        h('div', {}, h('a', { href: '/shop/' + encodeURIComponent(l.id) }, l.title), h('small', {}, money(l.unit_cents) + (l.kind === 'physical' ? '' : ' · ' + (l.kind === 'digital' ? 'download' : 'service'))),
          h('button', { class: 'linkbtn', type: 'button', onclick: () => { save(load().filter(x => x.id !== l.id)); draw(); } }, 'Remove')),
        h('div', { style: 'text-align:right' }, l.kind === 'physical'
          ? h('select', { 'aria-label': 'Quantity', onchange: ev => { const c = load(), x = c.find(i => i.id === l.id); if (x) x.qty = +ev.target.value; save(c); draw(); } },
              Array.from({ length: Math.min(10, l.stock == null ? 10 : l.stock) }, (_, i) => { const o = h('option', { value: i + 1 }, i + 1); if (i + 1 === l.qty) o.selected = true; return o; }))
          : null, h('div', {}, money(l.line_cents))))));
      const code = h('input', { placeholder: 'Discount code', value: rd(DKEY), maxlength: 40, 'aria-label': 'Discount code' });
      const side = h('div', { class: 'summary' }, h('h3', {}, 'Summary'),
        h('div', { class: 'disc' }, code, h('button', { class: 'btn soft small', type: 'button', onclick: () => { wr(DKEY, code.value.trim().toUpperCase()); draw(); } }, 'Apply')),
        res.discount_message ? h('p', { class: 'bad small-print' }, res.discount_message) : null,
        totals(res, false),
        h('p', { style: 'margin-top:18px' }, h('a', { class: 'btn dark', href: '/checkout' }, 'Checkout')));
      set(root, h('div', { class: 'cart-layout' }, lines, side), res.errors.length ? h('p', { class: 'bad' }, res.errors.join(' ')) : null);
    };
    draw();
  }

  // ---------- checkout ----------
  const form = $('#checkout-form');
  if (form) {
    const sum = $('#summary'), msg = $('#co-msg');
    let last = null;
    const method = () => (form.elements.shipping && form.elements.shipping.value) || 'delivery';
    const dateEl = form.elements.preferred_date;
    if (dateEl) dateEl.min = new Date().toISOString().slice(0, 10);
    const render = async () => {
      try { last = await price(method()); } catch (e) { sum.replaceChildren(h('p', { class: 'bad' }, e.message)); return; }
      if (!last || !last.lines.length) { sum.replaceChildren(h('p', {}, 'Your cart is empty. ', h('a', { href: '/shop' }, 'Back to the shop'))); form.hidden = true; return; }
      $('#ship-box').hidden = !last.needs_shipping;
      $('#addr').hidden = !(last.needs_shipping && method() === 'delivery');
      $('#book-box').hidden = !last.has_booking;
      set(sum, h('h3', {}, 'Order summary'),
        last.lines.map(l => h('div', { class: 'cart-line' },
          l.image ? h('img', { src: l.image, alt: '' }) : h('div', { class: 'ph' }),
          h('div', {}, l.title, h('small', {}, 'Qty ' + l.qty)), h('div', {}, money(l.line_cents)))),
        totals(last, true), last.discount_message ? h('p', { class: 'bad small-print' }, last.discount_message) : null,
        h('p', { class: 'small-print' }, h('a', { href: '/cart', class: 'inl' }, 'Edit cart')));
    };
    form.addEventListener('change', ev => { if (ev.target.name === 'shipping') render(); });
    render();
    form.addEventListener('submit', async ev => {
      ev.preventDefault(); msg.textContent = '';
      const f = new FormData(form), btn = $('#place');
      if (!form.reportValidity()) return;
      btn.disabled = true; btn.textContent = 'Placing order…';
      try {
        const out = await post('/api/store/checkout', {
          items: load(), discount: rd(DKEY), shipping: method(), name: f.get('name'), email: f.get('email'), phone: f.get('phone') || '',
          address: { line1: f.get('line1') || '', line2: f.get('line2') || '', suburb: f.get('suburb') || '', city: f.get('city') || '', province: f.get('province') || '', postcode: f.get('postcode') || '' },
          preferred_date: f.get('preferred_date') || '', preferred_time: f.get('preferred_time') || '', notes: f.get('notes') || '',
          payment: f.get('payment') || 'payfast', accept_terms: !!f.get('accept_terms'), website: f.get('website') || '',
        });
        save([]); wr(DKEY, '');
        location.href = out.url;
      } catch (err) { msg.textContent = err.message; btn.disabled = false; btn.textContent = 'Place order'; }
    });
  }

  // ---------- order page: go straight to PayFast after checkout ----------
  const pf = $('#pf-form');
  if (pf && /[?&]pay=1/.test(location.search)) pf.submit();
})();
