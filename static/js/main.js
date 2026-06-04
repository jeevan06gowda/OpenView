// ES Doctor - shared front-end helpers.
//
// Kept intentionally small for the skeleton. Chart.js and Bootstrap are loaded
// in base.html; future diagnostic pages can build on the helpers below.

(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    // Enable Bootstrap tooltips wherever they are declared.
    var triggers = [].slice.call(
      document.querySelectorAll('[data-bs-toggle="tooltip"]')
    );
    triggers.forEach(function (el) {
      // eslint-disable-next-line no-new
      new bootstrap.Tooltip(el);
    });
  });

  // Tiny helper future pages can reuse to spin up a Chart.js line chart.
  window.ESDoctor = window.ESDoctor || {};
  window.ESDoctor.renderLineChart = function (canvasId, labels, datasets) {
    var canvas = document.getElementById(canvasId);
    if (!canvas || typeof Chart === "undefined") {
      return null;
    }
    return new Chart(canvas.getContext("2d"), {
      type: "line",
      data: { labels: labels, datasets: datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { position: "bottom" } },
      },
    });
  };
})();
