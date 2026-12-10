// Catalogue page: live count and estimate, and "same as my last order".
(function () {
  var cat = JSON.parse(document.getElementById('cat-data').textContent);
  var again = JSON.parse(document.getElementById('again-data').textContent);
  var inputs = Array.prototype.slice.call(document.querySelectorAll('input[data-id]'));
  var count = document.getElementById('line-count');
  var total = document.getElementById('est-total');
  var btn = document.getElementById('review-btn');

  function update() {
    var n = 0, sum = 0;
    inputs.forEach(function (el) {
      var q = parseInt(el.value, 10);
      if (q > 0) { n += 1; sum += q * (cat.ptr[el.dataset.id] || 0); }
    });
    count.textContent = n;
    total.textContent = '₹' + Math.round(sum).toLocaleString('en-IN');
    btn.disabled = n === 0;
  }
  inputs.forEach(function (el) { el.addEventListener('input', update); });

  var again_btn = document.getElementById('again');
  if (again_btn) {
    again_btn.addEventListener('click', function () {
      inputs.forEach(function (el) { if (again[el.dataset.id]) el.value = again[el.dataset.id]; });
      update();
    });
  }
  update();
})();
