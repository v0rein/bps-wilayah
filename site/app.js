/* Lookup for the BPS <-> Kemendagri region-code bridge. No build step, no third-party requests. */
(function () {
  'use strict';

  var SAMPLE = /[?&]data=sample(&|$)/.test(location.search);
  var BASE = SAMPLE ? './sample/' : './data/'; // ponytail: explicit opt-in only, never falls back from data/ to sample/
  var PAGE = 50;
  var STALE_AFTER_DAYS = 45; // monthly refresh (cron day 1) plus slack
  var BPS_LEN = [2, 4, 7, 10];
  var KMD_LEN = [2, 4, 6, 10];
  var LEVEL = { prov: 'Provinsi', kab: 'Kabupaten/Kota', kec: 'Kecamatan', desa: 'Desa/Kelurahan' };
  var LEVEL_SHORT = { prov: 'Prov.', kab: 'Kab./Kota', kec: 'Kec.', desa: 'Desa' };
  var LEVEL_ORDER = { prov: 0, kab: 1, kec: 2, desa: 3 };
  var NF = new Intl.NumberFormat('id-ID');

  var $ = function (id) { return document.getElementById(id); };
  var meta = null, upper = null, bpsMap = null, kmdMap = null;
  var shardCache = {}; // prov -> Promise<rows>; dropped on failure so "Coba lagi" really retries
  var seq = 0, debounce = null, lastQuery = '';

  function icon(id) {
    var s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), u = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    s.setAttribute('class', 'ic'); s.setAttribute('viewBox', '0 0 18 18'); s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
    s.setAttribute('aria-hidden', 'true'); s.setAttribute('focusable', 'false');
    u.setAttribute('href', '#' + id); s.appendChild(u);
    return s;
  }

  function h(tag, props) {
    var el = document.createElement(tag), i, k;
    props = props || {};
    for (k in props) {
      if (k === 'class') el.className = props[k];
      else if (k === 'text') el.textContent = props[k];
      else el.setAttribute(k, props[k]);
    }
    for (i = 2; i < arguments.length; i++) {
      if (arguments[i] == null) continue;
      el.appendChild(typeof arguments[i] === 'string' ? document.createTextNode(arguments[i]) : arguments[i]);
    }
    return el;
  }

  /* ---------- theme ---------- */
  function applyTheme(t) {
    document.documentElement.dataset.theme = t;
    var tb = $('theme'); // fixed name + aria-pressed; icon shows the current theme
    tb.setAttribute('aria-pressed', t === 'dark' ? 'true' : 'false');
  }
  $('theme').addEventListener('click', function () {
    var t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('bw-theme', t); } catch (e) {}
    applyTheme(t);
  });
  applyTheme(document.documentElement.dataset.theme);

  /* ---------- loading ---------- */
  function fetchJson(what, url) {
    return fetch(url).then(function (res) {
      if (!res.ok) { var e = new Error('HTTP ' + res.status); e.what = what; e.url = url; throw e; }
      return res.json();
    }, function (err) {
      var e = new Error(err && err.message ? err.message : 'tidak dapat dihubungi'); e.what = what; e.url = url; throw e;
    }).then(function (j) { return j; }, function (e) {
      if (!e.what) { e.what = what; e.url = url; } // JSON parse failure
      throw e;
    });
  }

  function showAlert(title, body, retry) {
    var box = $('alert');
    box.textContent = '';
    box.appendChild(h('strong', { text: title }));
    box.appendChild(h('p', { text: body }));
    if (retry) {
      var b = h('button', { type: 'button', class: 'btn', text: 'Coba lagi' });
      b.addEventListener('click', retry);
      box.appendChild(b);
    }
    box.hidden = false;
  }
  function clearAlert() { $('alert').hidden = true; $('alert').textContent = ''; }
  function failText(e) { return e.url + ' gagal dimuat (' + e.message + ').'; }

  function renderMeta(m) {
    var d = new Date(m.updated + 'T00:00:00Z');
    var t = $('updated');
    t.textContent = isNaN(d) ? String(m.updated) : d.toLocaleDateString('id-ID', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
    t.setAttribute('datetime', m.updated);
    var p = $('periode');
    p.textContent = '';
    p.appendChild(document.createTextNode('Periode BPS '));
    p.appendChild(h('b', { text: String(m.periode_bps) }));
    p.appendChild(document.createTextNode(' → Kemendagri '));
    p.appendChild(h('b', { text: String(m.periode_kmd) }));
    if (!isNaN(d)) {
      var days = Math.floor((Date.now() - d.getTime()) / 864e5);
      if (days > STALE_AFTER_DAYS) {
        $('stale').textContent = 'Berumur ' + days + ' hari. Mungkin sudah ada versi lebih baru.';
        $('stale').hidden = false;
      }
    }
    $('stamp').hidden = false;

    $('attribution').textContent = m.attribution;
    $('attribution').hidden = false;
    var c = m.counts, total = c.prov + c.kab + c.kec + c.desa;
    $('counts').textContent = NF.format(total) + ' wilayah: ' + NF.format(c.prov) + ' provinsi, ' + NF.format(c.kab) + ' kabupaten/kota, ' +
      NF.format(c.kec) + ' kecamatan, ' + NF.format(c.desa) + ' desa. ' + NF.format(m.no_counterpart) + ' wilayah tanpa padanan Kemendagri.';
    $('counts').hidden = false;

    var ul = $('downloads'), k;
    ul.textContent = '';
    for (k in m.downloads) {
      if (!/^https:\/\//.test(m.downloads[k])) continue;
      ul.appendChild(h('li', null, h('a', { href: m.downloads[k], rel: 'noopener' }, k, icon('i-ext'))));
    }
  }

  function boot() {
    clearAlert();
    $('status').textContent = 'Memuat data…';
    fetchJson('index.json', BASE + 'index.json').then(function (m) {
      if (!m || !m.shards || !m.counts || !m.updated || !m.downloads) {
        var e = new Error('isinya tidak lengkap'); e.what = 'index.json'; e.url = BASE + 'index.json'; throw e;
      }
      meta = m;
      renderMeta(m);
      return fetchJson('upper.json', BASE + 'upper.json');
    }).then(function (rows) {
      var want = meta.counts.prov + meta.counts.kab + meta.counts.kec;
      if (!Array.isArray(rows) || rows.length !== want) {
        var e = new Error('berisi ' + (Array.isArray(rows) ? rows.length : 0) + ' baris, index.json menyebut ' + want); e.what = 'upper.json'; e.url = BASE + 'upper.json'; throw e;
      }
      upper = rows;
      bpsMap = new Map(); kmdMap = new Map();
      rows.forEach(function (r) {
        bpsMap.set(r[1], r);
        if (r[3]) { var a = kmdMap.get(r[3]); if (a) a.push(r); else kmdMap.set(r[3], [r]); }
      });
      var sel = $('scope');
      rows.filter(function (r) { return r[0] === 'prov' && meta.shards[r[1]]; })
        .sort(function (a, b) { return a[1] < b[1] ? -1 : 1; })
        .forEach(function (r) {
          sel.appendChild(h('option', { value: r[1], text: r[2] + ' (' + NF.format(meta.shards[r[1]].rows) + ' desa)' }));
        });
      sel.disabled = false;
      $('q').disabled = false;
      document.querySelectorAll('#search button').forEach(function (b) { b.disabled = false; });
      $('status').textContent = '';
      var q0 = new URLSearchParams(location.search).get('q');
      if (q0) { $('q').value = q0; run(q0); } else intro();
    }).catch(function (e) {
      $('status').textContent = '';
      $('results').textContent = '';
      showAlert('Data tidak dapat dimuat.', e.what + ': ' + failText(e) + ' Tidak ada data yang ditampilkan.', boot);
    });
  }

  function loadShard(p) {
    if (!shardCache[p]) {
      var s = meta.shards[p];
      if (!/^desa\/\d+\.json$/.test(s.file)) {
        return Promise.reject(Object.assign(new Error('nama berkas tidak valid'), { what: s.file, url: BASE + s.file }));
      }
      shardCache[p] = fetchJson(s.file, BASE + s.file).then(function (rows) {
        if (!Array.isArray(rows) || rows.length !== s.rows) {
          var e = new Error('berisi ' + (Array.isArray(rows) ? rows.length : 0) + ' baris, index.json menyebut ' + s.rows); e.what = s.file; e.url = BASE + s.file; throw e;
        }
        return rows;
      });
      shardCache[p].catch(function () { delete shardCache[p]; });
    }
    return shardCache[p];
  }

  /* ---------- search ---------- */
  function words(q) { return q.toLowerCase().split(/\s+/).filter(Boolean); }
  function hasAll(text, toks) { text = text.toLowerCase(); return toks.every(function (t) { return text.indexOf(t) !== -1; }); }
  var PREFIX = /^(kab\.|kabupaten|kota adm\.|kota administrasi|kota)\s+/i;
  function rank(r, toks, q) {
    var n = [r[2], r[4]].map(function (x) { return (x || '').replace(PREFIX, '').toLowerCase(); });
    var ql = q.toLowerCase();
    var s = (n[0] === ql || n[1] === ql) ? 0 : (n[0].indexOf(ql) === 0 || n[1].indexOf(ql) === 0) ? 1 : 2;
    return s * 10 + LEVEL_ORDER[r[0]];
  }

  function shardsForCode(d, isB, isK) {
    var out = [], pre = d.slice(0, 2), k;
    if (isB && meta.shards[pre]) out.push(pre);
    if (isK) {
      // Kemendagri village prefix is NOT the BPS province: find shards through kmd_prov.
      for (k in meta.shards) if (meta.shards[k].kmd_prov.indexOf(pre) !== -1 && out.indexOf(k) === -1) out.push(k);
    }
    return out;
  }

  function intro() {
    $('results').textContent = '';
    $('results').appendChild(h('div', { class: 'empty' },
      h('p', { text: 'Belum ada pencarian.' }),
      h('p', { text: 'Coba 3171: di BPS itu Jakarta Selatan, di Kemendagri itu Jakarta Pusat. Hasil kedua sistem ditampilkan berdampingan dengan label.' })));
  }

  function setUrl(q) {
    var u = new URL(location.href);
    if (q) u.searchParams.set('q', q); else u.searchParams.delete('q');
    history.replaceState(null, '', u);
  }

  function run(raw) {
    var me = ++seq, q = raw.trim();
    lastQuery = q;
    clearAlert();
    setUrl(q);
    if (!q) { $('status').textContent = ''; intro(); return; }
    if (/^[\d.\s]+$/.test(q) && /\d/.test(q)) return runCode(me, q, q.replace(/[.\s]/g, ''));
    return runName(me, q);
  }

  function fail(me, e) {
    if (me !== seq) return;
    $('results').textContent = '';
    $('status').textContent = '';
    showAlert('Berkas desa tidak dapat dimuat.', e.what + ': ' + failText(e) + ' Hasil ditahan supaya tidak tampak lengkap padahal tidak.', function () { run(lastQuery); });
  }

  function runCode(me, q, d) {
    var isB = BPS_LEN.indexOf(d.length) !== -1, isK = KMD_LEN.indexOf(d.length) !== -1;
    if (!isB && !isK) {
      $('status').textContent = 'Kode ' + d.length + ' digit tidak dikenal.';
      $('results').textContent = '';
      $('results').appendChild(h('div', { class: 'empty' },
        h('p', { text: 'Kode ' + d.length + ' digit bukan kode BPS maupun Kemendagri.' }),
        h('p', { text: 'BPS: 2 (provinsi), 4 (kabupaten/kota), 7 (kecamatan), 10 (desa). Kemendagri: 2, 4, 6 (kecamatan), 10.' })));
      return;
    }
    var need = d.length === 10 ? shardsForCode(d, isB, isK) : [];
    if (need.length) $('status').textContent = 'Memuat berkas desa…';
    Promise.all(need.map(function (p) { return loadShard(p).then(function (rows) { return { p: p, rows: rows }; }); })).then(function (loaded) {
      if (me !== seq) return;
      var b = [], k = [];
      if (d.length === 10) {
        loaded.forEach(function (s) {
          s.rows.forEach(function (r) {
            if (isB && s.p === d.slice(0, 2) && r[1] === d) b.push(r);
            if (isK && r[3] === d) k.push(r);
          });
        });
      } else {
        if (isB && bpsMap.has(d)) b.push(bpsMap.get(d));
        if (isK && kmdMap.has(d)) k = kmdMap.get(d).slice();
      }
      var both = b.filter(function (r) { return k.indexOf(r) !== -1; });
      k = k.filter(function (r) { return b.indexOf(r) === -1; });
      var groups = [];
      if (isB) groups.push({
        title: 'Sebagai kode BPS', rows: b, sys: 'bps', both: both,
        note: b.length ? null : 'Tidak ada wilayah dengan kode BPS ' + d + '.'
      });
      if (isK) groups.push({
        title: 'Sebagai kode Kemendagri', rows: k, sys: 'kmd', both: [],
        note: k.length ? null : (both.length ? 'Kode yang sama sudah tampil di atas (kode ini sama di kedua sistem).' : 'Tidak ada wilayah dengan kode Kemendagri ' + d + '.')
      });
      var total = b.length + k.length;
      render(groups, total, q, isB && isK ? 'Kode ' + d.length + ' digit bisa kode BPS atau Kemendagri, dan sering menunjuk wilayah berbeda. Periksa label sistem di tiap hasil.' : null, null);
    }).catch(function (e) { fail(me, e); });
  }

  function runName(me, q) {
    var toks = words(q);
    if (q.replace(/\s/g, '').length < 3) {
      $('status').textContent = 'Ketik minimal 3 huruf.';
      $('results').textContent = '';
      return;
    }
    var p = $('scope').value;
    if (p) $('status').textContent = 'Memuat berkas desa…';
    (p ? loadShard(p) : Promise.resolve([])).then(function (vill) {
      if (me !== seq) return;
      var rows = upper.concat(vill).filter(function (r) { return hasAll(r[2] + ' ' + (r[4] || ''), toks); });
      rows.sort(function (a, b) { return rank(a, toks, q) - rank(b, toks, q) || (a[1] < b[1] ? -1 : 1); });
      var scopeNote = p ? null : 'Nama desa tidak ikut dicari. Pilih provinsi di “Cari juga desa di” untuk mencari desa.';
      render([{ title: 'Cocok pada nama', rows: rows, sys: 'name', toks: toks, both: [], note: rows.length ? null : 'Tidak ada wilayah yang namanya memuat “' + q + '”.' }], rows.length, q, null, scopeNote);
    }).catch(function (e) { fail(me, e); });
  }

  /* ---------- render ---------- */
  function chainOf(r) {
    var out = [], p = r[5], n = 0, pr;
    while (p && n++ < 5) {
      pr = bpsMap.get(p);
      out.push({ code: p, row: pr });
      p = pr ? pr[5] : null;
    }
    return out;
  }

  function copyBtn(code, label) {
    var b = h('button', { type: 'button', class: 'copy', 'aria-label': 'Salin kode ' + label + ' ' + code });
    var tx = h('span', { text: 'Salin' });
    b.appendChild(icon('i-copy')); b.appendChild(tx);
    b.addEventListener('click', function () {
      copyText(code).then(function (ok) {
        var live = $('copy-status');
        live.textContent = '';
        setTimeout(function () { live.textContent = ok ? 'Tersalin: ' + code : 'Gagal menyalin ' + code; }, 40);
        if (!ok) return;
        tx.textContent = 'Tersalin'; b.classList.add('done');
        setTimeout(function () { tx.textContent = 'Salin'; b.classList.remove('done'); }, 1500);
      });
    });
    return b;
  }
  function copyText(t) {
    function legacy() {
      var ta = h('textarea', { 'aria-hidden': 'true', readonly: '' });
      ta.value = t; ta.style.cssText = 'position:fixed;left:-999px;top:0';
      document.body.appendChild(ta); ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) {}
      ta.remove();
      return ok;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(t).then(function () { return true; }, function () { return legacy(); });
    }
    return Promise.resolve(legacy());
  }

  function side(cls, sysName, code, name, hit) {
    var s = h('div', { class: 'side ' + cls + (hit ? ' hit' : '') });
    s.appendChild(h('p', { class: 'sys', text: sysName }));
    if (code) {
      s.appendChild(h('div', { class: 'code-row' }, h('span', { class: 'code', text: code }), copyBtn(code, sysName)));
      s.appendChild(h('p', { class: 'name', text: name }));
    } else {
      s.appendChild(h('p', { class: 'none' }, icon('i-none'), h('span', null, 'Tidak ada padanan Kemendagri', h('small', { text: 'BPS menyatakan wilayah ini tidak punya kode Kemendagri.' }))));
    }
    return s;
  }

  function card(r, g) {
    var bpsHit = false, kmdHit = false, why = '';
    if (g.sys === 'bps') { bpsHit = true; kmdHit = g.both.indexOf(r) !== -1; why = kmdHit ? 'Kode yang sama di kedua sistem' : 'Cocok sebagai kode BPS'; }
    else if (g.sys === 'kmd') { kmdHit = true; why = 'Cocok sebagai kode Kemendagri'; }
    else {
      bpsHit = hasAll(r[2], g.toks); kmdHit = !!r[4] && hasAll(r[4], g.toks);
      why = bpsHit && kmdHit ? 'Cocok pada nama BPS dan Kemendagri' : bpsHit ? 'Cocok pada nama BPS' : kmdHit ? 'Cocok pada nama Kemendagri' : 'Cocok pada gabungan nama';
    }
    var li = h('li', { class: 'card' });
    li.appendChild(h('h3', { class: 'sr', text: r[2] }));
    li.appendChild(h('div', { class: 'card-head' }, h('span', { class: 'lvl', text: LEVEL[r[0]] }), h('span', { class: 'matched', text: why })));
    li.appendChild(h('div', { class: 'pair' },
      side('bps', 'BPS', r[1], r[2], bpsHit),
      side('kmd', 'Kemendagri', r[3], r[4], kmdHit)));
    var ch = chainOf(r);
    if (ch.length) {
      var ol = h('ol');
      ch.forEach(function (c) {
        ol.appendChild(h('li', null,
          h('span', { class: 'lv', text: c.row ? LEVEL_SHORT[c.row[0]] + ' ' : '' }),
          c.row ? c.row[2] + ' ' : 'tidak ditemukan ',
          h('span', { class: 'c', text: '(' + c.code + ')' })));
      });
      li.appendChild(h('div', { class: 'chain' }, h('span', { class: 'chain-l', text: 'Induk menurut BPS' }), ol));
    }
    return li;
  }

  function render(groups, total, q, ambiguous, scopeNote) {
    $('status').textContent = NF.format(total) + " hasil untuk '" + q + "'";
    var box = $('results');
    box.textContent = '';
    if (ambiguous) box.appendChild(h('p', { class: 'hint', text: ambiguous }));
    groups.forEach(function (g) {
      var sec = h('section', { class: 'group' });
      sec.appendChild(h('h2', { text: g.title + (g.rows.length ? ' (' + NF.format(g.rows.length) + ')' : '') }));
      if (g.note) {
        sec.appendChild(h('p', { class: 'sub', text: g.note }));
      } else {
        var ul = h('ul', { class: 'cards' }), shown = 0, more = h('p', { class: 'more' });
        var fill = function () {
          g.rows.slice(shown, shown + PAGE).forEach(function (r) { ul.appendChild(card(r, g)); });
          shown = Math.min(shown + PAGE, g.rows.length);
          more.textContent = '';
          if (shown < g.rows.length) {
            var b = h('button', { type: 'button', class: 'btn', text: 'Tampilkan ' + Math.min(PAGE, g.rows.length - shown) + ' lagi (sisa ' + NF.format(g.rows.length - shown) + ')' });
            b.addEventListener('click', function () {
              var first = shown; fill();
              var nx = ul.children[first]; if (nx) { nx.tabIndex = -1; nx.focus(); }
            });
            more.appendChild(b);
          }
        };
        fill();
        sec.appendChild(ul);
        sec.appendChild(more);
      }
      box.appendChild(sec);
    });
    if (scopeNote) box.appendChild(h('div', { class: 'empty' }, h('p', { text: scopeNote })));
  }

  /* ---------- wiring ---------- */
  $('search').addEventListener('submit', function (e) { e.preventDefault(); clearTimeout(debounce); if (meta && upper) run($('q').value); });
  $('q').addEventListener('input', function () {
    clearTimeout(debounce);
    debounce = setTimeout(function () { if (meta && upper) run($('q').value); }, 350);
  });
  $('scope').addEventListener('change', function () { if (meta && upper && /\S/.test($('q').value) && !/^[\d.\s]+$/.test($('q').value)) run($('q').value); });
  document.querySelectorAll('.ex').forEach(function (b) {
    b.addEventListener('click', function () { $('q').value = b.dataset.q; run(b.dataset.q); $('q').focus(); });
  });

  if (SAMPLE) $('mode-banner').hidden = false;
  boot();
})();
