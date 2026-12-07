/* Loads the shared nav drawer into #sidebar-placeholder and wires up its behavior. */
(function () {
  var t = document.getElementById('sidebar-placeholder');
  if (!t) return;

  fetch('/partials/sidebar.html?v=20')
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
    .then(function (html) {
      // data-defer-images on the placeholder holds drawer images until the drawer first opens.
      var defer = t.hasAttribute('data-defer-images');
      var d = document.createElement('div');
      d.innerHTML = defer ? html.trim().replace(/<img ([^>]*?)src="/g, '<img $1data-src="') : html.trim();
      var root = d.firstElementChild;
      t.replaceWith(root);
      wire(root);
    })
    .catch(function () { t.removeAttribute('aria-busy'); });

  function norm(p) { return p.replace(/index\.html$/, '').replace(/\/+$/, '') || '/'; }

  function wire(root) {
    var burger = root.querySelector('.hamburger');
    var closeBtn = root.querySelector('.nav-close');
    var backdrop = root.querySelector('.nav-backdrop');

    function open() {
      root.querySelectorAll('img[data-src]').forEach(function (i) {
        i.src = i.getAttribute('data-src');
        i.removeAttribute('data-src');
      });
      root.classList.add('is-open');
      burger.setAttribute('aria-expanded', 'true');
      closeBtn.focus();
    }
    function close() {
      if (!root.classList.contains('is-open')) return;
      root.classList.remove('is-open');
      burger.setAttribute('aria-expanded', 'false');
      burger.focus();
    }

    burger.addEventListener('click', open);
    closeBtn.addEventListener('click', close);
    backdrop.addEventListener('click', close);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });

    var here = norm(location.pathname);
    root.querySelectorAll('.nav a[href]').forEach(function (a) {
      var href = norm(a.getAttribute('href'));
      // A section link is current on its pages too (the map link on /map/co/, a blog post under /blog/).
      if (href === here || (href !== '/' && here.indexOf(href + '/') === 0)) a.setAttribute('aria-current', 'page');
    });
  }
})();

/* Copy buttons next to email addresses. */
document.addEventListener('click', function (e) {
  var btn = e.target.closest && e.target.closest('.email-copy-btn');
  if (!btn) return;
  var email = btn.getAttribute('data-email'), label = btn.textContent, done = btn.getAttribute('data-done') || 'Copied';
  function ok() {
    btn.textContent = done; btn.classList.add('is-done');
    setTimeout(function () { btn.textContent = label; btn.classList.remove('is-done'); }, 1800);
  }
  function fallback() {
    var addr = btn.parentNode.querySelector('.email-addr');
    var r = document.createRange(); r.selectNodeContents(addr);
    var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r);
    try { if (document.execCommand('copy')) ok(); } catch (err) {}
  }
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(email).then(ok, fallback);
  else fallback();
});
