(() => {
  // Mobile menu
  const burger = document.getElementById('burger'), links = document.getElementById('links');
  if (burger && links) burger.addEventListener('click', () => {
    const open = links.classList.toggle('open');
    burger.setAttribute('aria-expanded', String(open));
  });


  // Nav hides on scroll down, returns on scroll up; hero photo drifts slower than the page
  const nav = document.querySelector('.nav'), photo = document.querySelector('.hero-photo');
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  let lastY = window.scrollY, ticking = false;
  const onScroll = () => {
    const y = window.scrollY;
    if (nav && !calm) {
      const menuOpen = links && links.classList.contains('open');
      if (y > lastY + 6 && y > 120 && !menuOpen) nav.classList.add('hide');
      else if (y < lastY - 6 || y < 120) nav.classList.remove('hide');
    }
    if (photo && !calm && y < window.innerHeight * 1.2) photo.style.setProperty('--py', (y * 0.22).toFixed(1) + 'px');
    lastY = y; ticking = false;
  };
  addEventListener('scroll', () => { if (!ticking) { ticking = true; requestAnimationFrame(onScroll); } }, { passive: true });
  onScroll();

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