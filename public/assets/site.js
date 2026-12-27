(() => {
  // Mobile menu
  const burger = document.getElementById('burger'), links = document.getElementById('links');
  if (burger && links) burger.addEventListener('click', () => {
    const open = links.classList.toggle('open');
    burger.setAttribute('aria-expanded', String(open));
  });

  // Fade-up on scroll (content is visible without JS; this only enhances)
  if ('IntersectionObserver' in window && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    const io = new IntersectionObserver(es => es.forEach(e => {
      if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
    }), { threshold: 0.12 });
    document.querySelectorAll('.work,.step,.skill,.row,.stats>div').forEach(el => { el.classList.add('rv'); io.observe(el); });
  }

  // Contact form: send to the form endpoint without leaving the page
  const form = document.getElementById('contact-form'), status = document.getElementById('form-status');
  if (form && form.action) form.addEventListener('submit', async e => {
    e.preventDefault();
    const btn = form.querySelector('button'); btn.disabled = true; status.textContent = 'Sending…';
    try {
      const r = await fetch(form.action, { method: 'POST', body: new FormData(form), headers: { Accept: 'application/json' } });
      if (!r.ok) throw new Error();
      form.reset(); status.textContent = 'Thank you, your message was sent. I will get back to you soon.';
    } catch { status.textContent = 'Something went wrong. Please email me directly instead.'; }
    btn.disabled = false;
  });

  // Count clicks on project links/files
  document.querySelectorAll('[data-track]').forEach(a => a.addEventListener('click', () => {
    try {
      navigator.sendBeacon('/api/track', new Blob([JSON.stringify({
        type: 'link_click', path: location.pathname, ref: '', label: a.dataset.track })], { type: 'application/json' }));
    } catch {}
  }));
})();
