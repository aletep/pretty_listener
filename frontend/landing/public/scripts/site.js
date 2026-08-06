const root = document.documentElement;

function resolveTheme(mode) {
  if (mode === 'light' || mode === 'dark') return mode;
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function updateTheme(mode) {
  root.dataset.themeMode = mode;
  root.dataset.theme = resolveTheme(mode);
  localStorage.setItem('pl-theme', mode);
}

document.querySelectorAll('[data-theme-toggle]').forEach((button) => {
  button.addEventListener('click', () => {
    const current = root.dataset.theme ?? resolveTheme('system');
    updateTheme(current === 'dark' ? 'light' : 'dark');
  });
});

window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
  if (root.dataset.themeMode === 'system') root.dataset.theme = resolveTheme('system');
});

document.querySelectorAll('[data-locale-select]').forEach((select) => {
  select.addEventListener('change', (event) => {
    const locale = event.target.value;
    localStorage.setItem('pl-locale', locale);
    const parts = window.location.pathname.split('/').filter(Boolean);
    if (['en', 'ru', 'de', 'fr', 'it', 'es', 'pt'].includes(parts[0])) parts.shift();
    const suffix = parts.length ? `${parts.join('/')}/` : '';
    window.location.assign(`/${locale}/${suffix}${window.location.hash}`);
  });
});

const menuButton = document.querySelector('[data-menu-toggle]');
const mobileNav = document.querySelector('[data-mobile-nav]');
if (menuButton && mobileNav) {
  menuButton.addEventListener('click', () => {
    const open = menuButton.getAttribute('aria-expanded') !== 'true';
    menuButton.setAttribute('aria-expanded', String(open));
    mobileNav.toggleAttribute('data-open', open);
  });
  mobileNav.querySelectorAll('a').forEach((link) => {
    link.addEventListener('click', () => {
      menuButton.setAttribute('aria-expanded', 'false');
      mobileNav.removeAttribute('data-open');
    });
  });
}

const observed = document.querySelectorAll('[data-reveal]');
if ('IntersectionObserver' in window) {
  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) {
        entry.target.setAttribute('data-visible', '');
        observer.unobserve(entry.target);
      }
    });
  }, { rootMargin: '0px 0px -8% 0px', threshold: 0.08 });
  observed.forEach((element) => observer.observe(element));
} else {
  observed.forEach((element) => element.setAttribute('data-visible', ''));
}
