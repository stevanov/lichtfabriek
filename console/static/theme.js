/* Dark / light theme. Loaded in <head> so the stored choice is applied
 * before the first paint. */
(function () {
  'use strict';
  var stored = null;
  try { stored = localStorage.getItem('lf-theme'); } catch (e) { /* storage blocked */ }
  var theme = stored === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', theme);

  document.addEventListener('DOMContentLoaded', function () {
    var button = document.getElementById('theme-btn');
    if (!button) return;
    var label = function () { button.textContent = theme === 'dark' ? '◑' : '◐'; };
    label();
    button.addEventListener('click', function () {
      theme = theme === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', theme);
      try { localStorage.setItem('lf-theme', theme); } catch (e) { /* storage blocked */ }
      label();
    });
  }, { once: true });
})();
