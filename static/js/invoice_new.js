// New invoice: pick a retailer, search products, build the lines, watch GST, credit and stock as you go.
// The server works every number out again when you save, so the totals it prints are the ones that count.
(function () {
  var data = JSON.parse(document.getElementById('inv-data').textContent);
  var meds = data.meds, byId = {};
  meds.forEach(function (m) { byId[m.id] = m; });
  var retailers = data.retailers, rById = {};
  retailers.forEach(function (r) { rById[r.id] = r; });

  var DRAFT_KEY = 'situs-invoice-draft';
  var lines = [];            // { id, qty, disc }
  var retailer = null;

  var $ = function (id) { return document.getElementById(id); };
  var form = $('inv-form'), search = $('search'), results = $('results'), hint = $('finder-hint');
  var retailerSel = $('retailer'), card = $('r-card');
  var body = $('lines'), table = $('lines-table'), emptyMsg = $('empty-slip'), itemsField = $('items-field');
  var saveBtn = $('save-btn'), saveWhy = $('save-why'), clearBtn = $('clear-btn'), copyBtn = $('copy-last');
  var creditNote = $('credit-note'), modeRow = $('mode-row'), toast = $('toast'), bar = $('bill-bar');
  var noteField = $('note'), payMode = $('pay-mode');
  var radios = form.querySelectorAll('input[name="terms"]');

  function money(n) {
    return '₹' + Number(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function r2(x) { return Math.round(x * 100 + 1e-7) / 100; }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function daysUntil(iso) {
    if (!iso) return null;
    return Math.round((new Date(iso + 'T00:00:00') - new Date(data.today + 'T00:00:00')) / 86400000);
  }
  function prettyDate(iso) {
    return new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
  }
  function say(text) {
    toast.textContent = text;
    toast.hidden = false;
    clearTimeout(say.timer);
    say.timer = setTimeout(function () { toast.hidden = true; }, 3400);
  }
  function terms() {
    for (var i = 0; i < radios.length; i++) if (radios[i].checked) return radios[i].value;
    return 'Cash';
  }
  function setTerms(value) {
    for (var i = 0; i < radios.length; i++) radios[i].checked = radios[i].value === value;
  }

  // ---------- schemes, stock and prices

  function freeFor(m, qty) {
    return (m.scheme_buy > 0 && m.scheme_free > 0) ? Math.floor(qty / m.scheme_buy) * m.scheme_free : 0;
  }
  function fit(m, qty) {            // largest quantity whose billed + free units are in stock
    qty = Math.min(qty, m.stock);
    while (qty > 0 && qty + freeFor(m, qty) > m.stock) qty--;
    return qty;
  }
  function blocked(m) {
    if (m.stock <= 0) return 'Out of stock';
    var d = daysUntil(m.expiry);
    if (d !== null && d < 0) return 'Expired';
    return '';
  }
  function schemeText(m) {
    return m.scheme_buy > 0 && m.scheme_free > 0 ? 'Buy ' + m.scheme_buy + ', get ' + m.scheme_free + ' free' : '';
  }

  // ---------- retailer

  function populateRetailers() {
    retailerSel.innerHTML = '<option value="">Choose a pharmacy or medical store</option>' + retailers.map(function (r) {
      return '<option value="' + r.id + '">' + esc(r.name) + (r.city ? ', ' + esc(r.city) : '') + '</option>';
    }).join('');
  }

  function pickRetailer(id) {
    retailer = id ? (rById[id] || null) : null;
    retailerSel.value = retailer ? String(retailer.id) : '';
    var creditOk = retailer && retailer.credit_limit > 0;
    radios[1].disabled = !creditOk;
    radios[1].parentNode.classList.toggle('off', !creditOk);
    if (!creditOk) setTerms('Cash');
    else if (terms() === 'Cash' && !pickRetailer.keepTerms) setTerms('Credit');
    copyBtn.hidden = !(retailer && data.last[retailer.id]);
    renderCard();
    refresh();
  }

  function intra() {
    return !retailer || !retailer.state || !data.shop_state || retailer.state === data.shop_state;
  }

  function renderCard() {
    if (!retailer) { card.hidden = true; return; }
    var r = retailer, html = '<strong>' + esc(r.kind) + (r.city ? ' in ' + esc(r.city) : '') + '</strong>';
    html += '<span>' + (intra() ? 'Same state, so CGST + SGST apply.' : 'Another state (' + esc(r.state) + '), so IGST applies.') + '</span>';
    if (r.credit_limit > 0) {
      html += '<span>Credit limit ' + money(r.credit_limit) + ' for ' + r.credit_days + ' days. Owes ' + money(Math.max(r.outstanding, 0)) + ' now.</span>';
      if (r.overdue > 0.005) html += '<span class="bad">' + money(r.overdue) + ' of that is already overdue.</span>';
    } else {
      html += '<span>Cash only. No credit limit has been set.</span>';
    }
    card.innerHTML = html;
    card.hidden = false;
  }

  retailerSel.addEventListener('change', function () {
    pickRetailer.keepTerms = false;
    pickRetailer(Number(retailerSel.value) || null);
  });
  Array.prototype.forEach.call(radios, function (r) { r.addEventListener('change', refresh); });
  payMode.addEventListener('change', saveDraft);
  noteField.addEventListener('input', saveDraft);

  // ---------- product search

  function find(query) {
    var words = query.toLowerCase().split(/\s+/).filter(Boolean);
    return meds.filter(function (m) {
      var hay = (m.name + ' ' + m.generic + ' ' + m.category).toLowerCase();
      return words.every(function (w) { return hay.indexOf(w) !== -1; });
    }).sort(function (a, b) {
      return (blocked(a) ? 1 : 0) - (blocked(b) ? 1 : 0) || a.name.localeCompare(b.name);
    }).slice(0, 40);
  }

  function resultRow(m) {
    var why = blocked(m), d = daysUntil(m.expiry);
    var stockText = why || (m.stock.toLocaleString('en-IN') + ' in stock');
    var stockClass = why ? 'bad' : (m.stock <= m.reorder_level ? 'warn' : '');
    var sub = [m.generic, m.category].filter(Boolean).join(' · ');
    var extra = [];
    if (m.pack_size > 1) extra.push('pack of ' + m.pack_size);
    if (schemeText(m)) extra.push(schemeText(m));
    if (!why && d !== null && d <= 90) extra.push('expires in ' + d + ' days');
    return '<li><button type="button" class="result" data-id="' + m.id + '"' + (why ? ' disabled' : '') + '>' +
      '<span class="r-name">' + esc(m.name) + '</span>' +
      '<span class="r-price">' + money(m.ptr) + '</span>' +
      '<span class="r-sub">' + esc(sub + (extra.length ? (sub ? ' · ' : '') + extra.join(' · ') : '')) + '</span>' +
      '<span class="r-stock ' + stockClass + '">' + esc(stockText) + '</span>' +
      '</button></li>';
  }

  function renderResults() {
    var q = search.value.trim(), html = '';
    if (!q) {
      var popular = (data.popular || []).map(function (id) { return byId[id]; }).filter(Boolean);
      if (popular.length) html = '<li class="group">Shipped most in the last 30 days</li>' + popular.map(resultRow).join('');
      hint.hidden = false;
    } else {
      var list = find(q);
      html = list.length ? list.map(resultRow).join('') :
        '<li class="no-results">Nothing in your product list matches "' + esc(q) + '". Try the generic name, or <a href="/stock/new">add the product</a>.</li>';
    }
    results.innerHTML = html;
  }

  results.addEventListener('click', function (e) {
    var btn = e.target.closest('.result');
    if (btn && !btn.disabled) add(Number(btn.dataset.id));
  });
  search.addEventListener('input', renderResults);
  search.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      var first = results.querySelector('.result:not([disabled])');
      if (first) add(Number(first.dataset.id));
    } else if (e.key === 'Escape') {
      search.value = '';
      renderResults();
    }
  });
  document.addEventListener('keydown', function (e) {
    var tag = (e.target.tagName || '').toLowerCase();
    if (e.key === '/' && tag !== 'input' && tag !== 'select' && tag !== 'textarea') {
      e.preventDefault();
      search.focus();
      search.select();
    }
  });

  // ---------- the lines

  function step(m) { return Math.max(m.pack_size || 1, 1); }

  function add(id) {
    var m = byId[id];
    if (!m || blocked(m)) return;
    var line = lines.filter(function (l) { return l.id === id; })[0];
    if (line) {
      var more = fit(m, line.qty + step(m));
      if (more > line.qty) line.qty = more;
      else say('No more ' + m.name + ' in stock: ' + m.stock + ' available including free units.');
    } else {
      var q = fit(m, step(m));
      if (q < 1) { say('Not enough ' + m.name + ' in stock.'); return; }
      lines.push({ id: id, qty: q, disc: 0 });
    }
    renderLines(id);
    search.focus();
    search.select();
  }

  function lineNote(m, l) {
    var notes = [], d = daysUntil(m.expiry);
    if (d !== null && d <= 90) notes.push('Expires in ' + d + ' days. Retailer should know.');
    var left = m.stock - l.qty - freeFor(m, l.qty);
    if (left === 0) notes.push('This takes the last of the stock.');
    else if (left > 0 && left <= m.reorder_level) notes.push('Only ' + left + ' will be left.');
    return notes.join(' ');
  }

  function renderLines(freshId) {
    body.innerHTML = lines.map(function (l) {
      var m = byId[l.id], note = lineNote(m, l);
      return '<tr class="line' + (l.id === freshId ? ' fresh' : '') + '" data-id="' + l.id + '">' +
        '<td class="l-prod"><strong>' + esc(m.name) + '</strong>' +
          '<small>' + money(m.ptr) + ' each · GST ' + m.gst_rate + '%' + (m.mrp ? ' · MRP ' + money(m.mrp) : '') + (m.pack_size > 1 ? ' · pack of ' + m.pack_size : '') + '</small>' +
          '<span class="l-free"></span>' +
          (note ? '<span class="l-note">' + esc(note) + '</span>' : '') + '</td>' +
        '<td class="l-qty"><span class="stepper">' +
          '<button type="button" data-act="dec" aria-label="Fewer ' + esc(m.name) + '">−</button>' +
          '<input type="number" class="q-in" min="1" max="' + m.stock + '" value="' + l.qty + '" aria-label="Quantity of ' + esc(m.name) + '">' +
          '<button type="button" data-act="inc" aria-label="More ' + esc(m.name) + '">+</button></span></td>' +
        '<td class="num"><input type="number" class="d-in" min="0" max="100" step="0.5" value="' + (l.disc || 0) + '" aria-label="Discount percent for ' + esc(m.name) + '"></td>' +
        '<td class="num l-amt">₹0.00</td>' +
        '<td class="l-x"><button type="button" class="link" data-act="remove" aria-label="Remove ' + esc(m.name) + '">×</button></td>' +
        '</tr>';
    }).join('');
    refresh();
  }

  function lineFor(el) {
    var id = Number(el.closest('tr').dataset.id);
    return lines.filter(function (l) { return l.id === id; })[0];
  }

  body.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-act]');
    if (!btn) return;
    var l = lineFor(btn), m = byId[l.id];
    if (btn.dataset.act === 'inc') {
      var more = fit(m, l.qty + step(m));
      if (more > l.qty) l.qty = more; else say('Only ' + m.stock + ' of ' + m.name + ' in stock, including free units.');
    } else if (btn.dataset.act === 'dec') {
      l.qty -= step(m);
      if (l.qty < 1) lines = lines.filter(function (x) { return x !== l; });
    } else {
      lines = lines.filter(function (x) { return x !== l; });
    }
    renderLines();
  });

  body.addEventListener('input', function (e) {            // live totals while typing, without redrawing the row
    var l = lineFor(e.target), m = byId[l.id];
    if (e.target.classList.contains('q-in')) {
      l.qty = Math.max(0, parseInt(e.target.value, 10) || 0);
    } else if (e.target.classList.contains('d-in')) {
      l.disc = Math.min(100, Math.max(0, parseFloat(e.target.value) || 0));
    }
    refresh(true);
  });

  body.addEventListener('change', function (e) {           // tidy up once the field is left
    var l = lineFor(e.target), m = byId[l.id];
    if (e.target.classList.contains('q-in')) {
      if (l.qty < 1) { lines = lines.filter(function (x) { return x !== l; }); }
      else {
        var ok = fit(m, l.qty);
        if (ok < l.qty) say('Only ' + m.stock + ' of ' + m.name + ' in stock, including free units. Quantity set to ' + ok + '.');
        l.qty = ok;
        if (l.qty < 1) lines = lines.filter(function (x) { return x !== l; });
      }
    }
    renderLines();
  });

  copyBtn.addEventListener('click', function () {
    var last = retailer && data.last[retailer.id];
    if (!last) return;
    var added = 0, skipped = 0;
    last.forEach(function (x) {
      var m = byId[x.id];
      if (!m || blocked(m)) { skipped++; return; }
      var q = fit(m, x.qty);
      if (q < 1) { skipped++; return; }
      var existing = lines.filter(function (l) { return l.id === x.id; })[0];
      if (existing) existing.qty = q; else lines.push({ id: x.id, qty: q, disc: 0 });
      added++;
    });
    renderLines();
    say(added + ' product' + (added === 1 ? '' : 's') + ' copied' + (skipped ? ', ' + skipped + ' skipped because they are out of stock or expired' : '') + '. Quantities are capped at what is in stock.');
  });

  // ---------- totals (same rounding rules as billing.py)

  function totals() {
    var gross = 0, taxable = 0, tax = 0, per = [];
    lines.forEach(function (l) {
      var m = byId[l.id];
      var g = r2(l.qty * m.ptr), t = r2(l.qty * m.ptr * (1 - l.disc / 100)), x = r2(t * m.gst_rate / 100);
      gross += g; taxable += t; tax += x;
      per.push({ taxable: t, free: freeFor(m, l.qty) });
    });
    gross = r2(gross); taxable = r2(taxable); tax = r2(tax);
    var cgst = 0, sgst = 0, igst = 0;
    if (intra()) { cgst = r2(tax / 2); sgst = r2(tax - cgst); } else { igst = tax; }
    var raw = r2(taxable + tax), total = Math.round(raw + 1e-7);
    return { gross: gross, discount: r2(gross - taxable), taxable: taxable, cgst: cgst, sgst: sgst, igst: igst,
             round: r2(total - raw), total: total, per: per };
  }

  function refresh(typing) {
    var t = totals();
    var rows = body.querySelectorAll('tr.line');
    for (var i = 0; i < rows.length; i++) {
      rows[i].querySelector('.l-amt').textContent = money(t.per[i].taxable);
      rows[i].querySelector('.l-free').textContent = t.per[i].free ? '+ ' + t.per[i].free + ' free (scheme)' : '';
    }
    $('s-taxable').textContent = money(t.taxable);
    $('s-disc').textContent = money(t.discount);
    $('row-disc').hidden = t.discount < 0.005;
    $('s-cgst').textContent = money(t.cgst);
    $('s-sgst').textContent = money(t.sgst);
    $('s-igst').textContent = money(t.igst);
    $('row-cgst').hidden = $('row-sgst').hidden = !intra();
    $('row-igst').hidden = intra();
    $('s-round').textContent = (t.round < 0 ? '−' : '') + money(Math.abs(t.round));
    $('s-total').textContent = money(t.total);

    table.hidden = lines.length === 0;
    emptyMsg.hidden = lines.length > 0;
    clearBtn.hidden = lines.length === 0;
    modeRow.hidden = terms() !== 'Cash';

    // credit position
    var problem = '', info = '';
    if (retailer && terms() === 'Credit') {
      var after = Math.max(retailer.outstanding, 0) + t.total;
      var due = new Date(data.today + 'T00:00:00');
      due.setDate(due.getDate() + retailer.credit_days);
      info = 'Due ' + prettyDate(due.toISOString().slice(0, 10)) + '. Owes ' + money(Math.max(retailer.outstanding, 0)) +
             ' now, ' + money(after) + ' after this invoice, against a limit of ' + money(retailer.credit_limit) + '.';
      if (after > retailer.credit_limit + 0.005) {
        problem = 'This invoice would take them ' + money(after - retailer.credit_limit) + ' over the credit limit. Collect a payment first, or raise the limit on their page.';
      }
      if (retailer.overdue > 0.005) info += ' ' + money(retailer.overdue) + ' is already overdue.';
    }
    creditNote.hidden = !info;
    creditNote.className = 'credit-note' + (problem ? ' bad' : '');
    creditNote.textContent = problem ? problem + ' ' + info : info;

    var why = '';
    if (!retailer) why = 'Choose a retailer to continue.';
    else if (!lines.length) why = 'Add at least one product.';
    else if (problem) why = 'Resolve the credit limit first.';
    saveBtn.disabled = !!why;
    saveWhy.textContent = why;

    var units = lines.reduce(function (n, l) { return n + l.qty; }, 0);
    bar.hidden = lines.length === 0;
    $('bar-count').textContent = lines.length + (lines.length === 1 ? ' product, ' : ' products, ') + units.toLocaleString('en-IN') + ' units';
    $('bar-total').textContent = money(t.total);

    itemsField.value = JSON.stringify(lines.filter(function (l) { return l.qty > 0; }));
    saveDraft();
  }

  clearBtn.addEventListener('click', function () {
    if (confirm('Clear everything on this invoice?')) {
      lines = [];
      noteField.value = '';
      renderLines();
      search.focus();
    }
  });

  form.addEventListener('submit', function (e) {
    if (saveBtn.disabled) { e.preventDefault(); return; }
    itemsField.value = JSON.stringify(lines.filter(function (l) { return l.qty > 0; }));
    saveBtn.disabled = true;           // stops a double click from saving the invoice twice
  });

  // ---------- draft, so a refresh or a refused save doesn't lose a half-made invoice

  var ready = false;   // don't overwrite the stored draft while the page is still setting up

  function saveDraft() {
    if (!ready) return;
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify({
        retailer: retailer ? retailer.id : null, lines: lines, terms: terms(), mode: payMode.value, note: noteField.value
      }));
    } catch (e) { /* storage can be blocked; the page still works */ }
  }

  function restoreDraft() {
    var draft = null;
    try { draft = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null'); } catch (e) { draft = null; }
    var wanted = data.preselect || (draft && draft.retailer) || null;
    if (draft && (!data.preselect || data.preselect === draft.retailer)) {
      lines = (draft.lines || []).filter(function (l) { return byId[l.id] && !blocked(byId[l.id]); })
        .map(function (l) { return { id: l.id, qty: Math.max(1, fit(byId[l.id], l.qty) || 1), disc: l.disc || 0 }; })
        .filter(function (l) { return fit(byId[l.id], l.qty) > 0; });
      noteField.value = draft.note || '';
      if (draft.mode) payMode.value = draft.mode;
      if (lines.length && !data.preselect) say('Your unsaved invoice was restored.');
    }
    pickRetailer.keepTerms = !!(draft && draft.terms && (!data.preselect || data.preselect === draft.retailer));
    if (pickRetailer.keepTerms) setTerms(draft.terms);
    pickRetailer(wanted);
    if (pickRetailer.keepTerms && retailer && retailer.credit_limit <= 0) setTerms('Cash');
    renderLines();
  }

  populateRetailers();
  renderResults();
  renderLines();
  restoreDraft();
  ready = true;
  saveDraft();
  if (!retailer) retailerSel.focus(); else search.focus();
})();
