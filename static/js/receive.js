// Receive a delivery: rows of medicine + quantity, with a hint about what is on the shelf now.
(function () {
  var data = JSON.parse(document.getElementById('med-data').textContent);
  var meds = data.meds;
  var byName = {};
  var byId = {};
  meds.forEach(function (m) { byName[m.name.toLowerCase()] = m; byId[m.id] = m; });

  var body = document.getElementById('rows');

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function fmtDate(iso) {
    if (!iso) return 'no expiry set';
    var d = new Date(iso + 'T00:00:00');
    return 'expires ' + d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
  }

  function addRow(med) {
    var tr = document.createElement('tr');
    tr.innerHTML =
      '<td><input class="med-input" list="med-list" placeholder="Start typing a name" autocomplete="off" aria-label="Medicine">' +
      '<input type="hidden" name="med_id"><small class="info"></small></td>' +
      '<td><input type="number" name="qty" min="1" aria-label="Quantity received"></td>' +
      '<td><input name="batch" aria-label="Batch number"></td>' +
      '<td><input type="date" name="expiry" aria-label="Expiry date"></td>' +
      '<td><input type="number" name="cost" min="0" step="0.01" inputmode="decimal" aria-label="Cost each"></td>' +
      '<td><button type="button" class="link rm">Remove</button></td>';
    body.appendChild(tr);
    if (med) {
      tr.querySelector('.med-input').value = med.name;
      pick(tr, med);
    }
    return tr;
  }

  function pick(tr, med) {
    tr.querySelector('input[name="med_id"]').value = med ? med.id : '';
    var info = tr.querySelector('.info');
    if (!med) { info.textContent = ''; return; }
    info.textContent = med.stock + ' on the shelf now, ' + fmtDate(med.expiry) + (med.batch ? ', batch ' + med.batch : '');
    var cost = tr.querySelector('input[name="cost"]');
    if (!cost.value && med.cost) cost.value = med.cost;
  }

  body.addEventListener('input', function (e) {
    if (!e.target.classList.contains('med-input')) return;
    var tr = e.target.closest('tr');
    pick(tr, byName[e.target.value.trim().toLowerCase()] || null);
  });

  body.addEventListener('click', function (e) {
    if (!e.target.classList.contains('rm')) return;
    e.target.closest('tr').remove();
    if (!body.children.length) addRow();
  });

  document.getElementById('add-row').addEventListener('click', function () {
    addRow().querySelector('.med-input').focus();
  });

  document.getElementById('receive-form').addEventListener('submit', function (e) {
    var bad = Array.prototype.some.call(body.querySelectorAll('tr'), function (tr) {
      var typed = tr.querySelector('.med-input').value.trim();
      return typed && !tr.querySelector('input[name="med_id"]').value;
    });
    if (bad) {
      e.preventDefault();
      alert('One of the medicine names doesn\'t match your stock list. Pick it from the suggestions, or add it on the Stock page first.');
    }
  });

  var start = data.preselect ? byId[data.preselect] : null;
  addRow(start);
  if (!start) {
    addRow();
    addRow();
  }
  body.querySelector('.med-input').focus();
})();
