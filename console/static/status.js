/* Keeps the "what is the Pi doing" strip current without a page reload. */
(function () {
  'use strict';
  var box = document.getElementById('pi-status');
  if (!box || !window.fetch) return;
  var text = document.getElementById('pi-status-text');
  var notes = document.getElementById('pi-status-notes');

  function show(view) {
    box.className = 'pi-status ' + view.level;
    text.textContent = view.headline;
    notes.textContent = '';
    view.notes.forEach(function (note) {
      var item = document.createElement('li');
      item.textContent = note;
      notes.appendChild(item);
    });
  }

  function refresh() {
    if (document.hidden) return;
    fetch(box.dataset.url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (response) {
        // a redirect means the session ended: leave the last known state
        return response.ok && !response.redirected ? response.json() : null;
      })
      .then(function (view) { if (view && view.headline) show(view); })
      .catch(function () { /* offline: try again next time */ });
  }

  setInterval(refresh, 5000);
})();
