// Forecast page: auto-submit the options, keep the order total live, print only what needs ordering.
(function () {
  var form = document.getElementById('plan-form');
  if (form) {
    form.querySelectorAll('select').forEach(function (s) { s.addEventListener('change', function () { form.submit(); }); });
  }

  var table = document.getElementById('plan-table');
  if (!table) return;
  var costEl = document.getElementById('order-cost');
  var rows = Array.prototype.slice.call(table.querySelectorAll('tbody tr'));

  function inr0(n) {
    var s = String(Math.round(n));
    var tail = s.slice(-3), head = s.slice(0, -3);
    if (head) head = head.replace(/\B(?=(\d{2})+(?!\d))/g, ',') + ',';
    return '₹' + head + tail;
  }

  function recount() {
    var total = 0;
    rows.forEach(function (tr) {
      var qty = parseInt(tr.querySelector('.order input').value, 10) || 0;
      total += qty * parseFloat(tr.dataset.cost || 0);
      if (qty > 0) tr.removeAttribute('data-zero'); else tr.setAttribute('data-zero', '1');
    });
    if (costEl) costEl.textContent = inr0(total);
  }

  table.addEventListener('input', function (e) {
    if (e.target.closest('.order')) recount();
  });

  // by default only the products that need action are shown; the button reveals the rest
  var all = document.getElementById('toggle-all');
  function applyFilter(showAll) {
    rows.forEach(function (tr) {
      var skip = tr.dataset.status === 'ok' || tr.dataset.status === 'plenty' || tr.dataset.status === 'nodata';
      tr.hidden = !showAll && skip;
    });
  }
  if (all) {
    applyFilter(false);
    all.addEventListener('click', function () {
      var on = all.getAttribute('aria-pressed') !== 'true';
      all.setAttribute('aria-pressed', on);
      all.textContent = on ? 'Hide products that need nothing' : 'Show products that need nothing';
      applyFilter(on);
    });
  }

  var print = document.getElementById('print-order');
  if (print) {
    print.addEventListener('click', function () {
      document.body.classList.add('print-order');
      window.print();
      document.body.classList.remove('print-order');
    });
  }
})();
