/* Freigabe-Auswahl: Nur ich / Bestimmte Benutzer / Alle (öffentlich) + „andere dürfen bearbeiten“. */
function Teilen(root, opt) {
  var sel = {}, andere = (opt.benutzer || []).filter(function (u) { return u !== opt.ich; });
  (opt.geteilt || []).forEach(function (u) { sel[u] = 1; });
  var mode = opt.sichtbarkeit === 'global' ? 'alle' : ((opt.geteilt || []).length ? 'bestimmte' : 'ich');
  function e(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  root.innerHTML =
    '<div class="t-modes">' +
    '<label class="t-mode" data-m="ich"><input type="radio" name="t-mode" value="ich"><b>Nur ich</b><span>privat</span></label>' +
    '<label class="t-mode" data-m="bestimmte"><input type="radio" name="t-mode" value="bestimmte"><b>Bestimmte Benutzer</b><span>du wählst aus, wer es bekommt</span></label>' +
    '<label class="t-mode" data-m="alle"><input type="radio" name="t-mode" value="alle"><b>Alle (öffentlich)</b><span>jeder angemeldete Benutzer</span></label>' +
    '</div>' +
    '<div class="t-users"><div class="t-label"></div>' +
    '<div class="t-dd"><button type="button" class="btn t-dd-btn"></button>' +
    '<div class="t-dd-menu" hidden><input type="text" class="t-search" placeholder="Benutzer suchen …">' +
    '<div class="t-actions"><button type="button" data-a="all">Alle auswählen</button><button type="button" data-a="none">Keine</button></div>' +
    '<div class="t-list"></div></div></div>' +
    '<div class="t-chips"></div></div>' +
    '<label class="t-check"><input type="checkbox" class="t-edit"> Andere dürfen den Inhalt bearbeiten</label>' +
    '<div class="t-hint">Gilt für alle, die das Blatt sehen. Freigabe, Umbenennen und Löschen bleiben bei dir.</div>';
  var q = function (s) { return root.querySelector(s); };
  q('.t-edit').checked = !!opt.andere_bearbeiten;
  function changed() { if (opt.onChange) opt.onChange(value()); }
  function list() {
    var f = q('.t-search').value.trim().toLowerCase();
    var us = andere.filter(function (u) { return !f || u.indexOf(f) >= 0; });
    q('.t-list').innerHTML = andere.length ? (us.length ? us.map(function (u) {
      return '<label><input type="checkbox" value="' + e(u) + '"' + (sel[u] ? ' checked' : '') + '> ' + e(u) + '</label>';
    }).join('') : '<div class="small muted">Niemand gefunden.</div>') : '<div class="small muted">Noch keine anderen Benutzer registriert.</div>';
  }
  function draw() {
    root.querySelectorAll('.t-mode').forEach(function (l) {
      l.classList.toggle('on', l.dataset.m === mode);
      l.querySelector('input').checked = l.dataset.m === mode;
    });
    q('.t-users').hidden = mode === 'ich';
    q('.t-label').textContent = mode === 'alle'
      ? 'Zusätzlich direkt schicken an (optional; nur bei direkt Geschickten siehst du die Antworten):'
      : 'Empfänger (sie sehen das Blatt unter „Mit mir geteilt“, du siehst ihren Fortschritt und ihre Antworten):';
    var n = Object.keys(sel).length;
    q('.t-dd-btn').innerHTML = '<span>' + (n ? n + ' ausgewählt' : 'Benutzer auswählen') + '</span><span>▾</span>';
    q('.t-chips').innerHTML = Object.keys(sel).sort().map(function (u) {
      return '<span class="t-chip">' + e(u) + '<button type="button" data-rm="' + e(u) + '" title="Entfernen">×</button></span>';
    }).join('');
  }
  root.addEventListener('change', function (ev) {
    var t = ev.target;
    if (t.name === 't-mode') { mode = t.value; draw(); changed(); }
    else if (t.closest('.t-list')) { if (t.checked) sel[t.value] = 1; else delete sel[t.value]; draw(); changed(); }
    else if (t.classList.contains('t-edit')) changed();
  });
  root.addEventListener('input', function (ev) { if (ev.target.classList.contains('t-search')) list(); });
  root.addEventListener('click', function (ev) {
    var t = ev.target;
    if (t.closest('.t-dd-btn')) {
      var m = q('.t-dd-menu'); m.hidden = !m.hidden; if (!m.hidden) { list(); q('.t-search').focus(); } return;
    }
    if (t.dataset.a === 'all') { andere.forEach(function (u) { sel[u] = 1; }); list(); draw(); changed(); }
    if (t.dataset.a === 'none') { sel = {}; list(); draw(); changed(); }
    if (t.dataset.rm) { delete sel[t.dataset.rm]; list(); draw(); changed(); }
  });
  document.addEventListener('click', function (ev) { if (!root.querySelector('.t-dd').contains(ev.target)) q('.t-dd-menu').hidden = true; });
  function value() {
    return { sichtbarkeit: mode === 'alle' ? 'global' : 'privat',
             geteilt: mode === 'ich' ? [] : Object.keys(sel).sort(),
             andere_bearbeiten: q('.t-edit').checked };
  }
  draw();
  return { value: value };
}
