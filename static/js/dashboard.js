// ES Doctor - operations dashboard charts.
//
// Reads the diagnostics payload embedded by the server in
// <script id="dashboard-data"> and renders three Chart.js charts:
//   * Heap usage by node (bar, colour-coded by utilisation)
//   * Disk usage by node (bar, colour-coded by utilisation)
//   * Top 10 largest indices (horizontal bar)
//
// Chart.js is loaded globally in base.html.

(function () {
  "use strict";

  // Bootstrap-aligned palette so charts match the rest of the UI.
  var COLORS = {
    success: "#198754",
    warning: "#ffc107",
    danger: "#dc3545",
    primary: "#0d6efd",
    grid: "rgba(0,0,0,0.06)",
  };

  // Map a 0-100 utilisation value to a contextual colour.
  function usageColor(value) {
    if (value == null) return COLORS.primary;
    if (value < 70) return COLORS.success;
    if (value < 85) return COLORS.warning;
    return COLORS.danger;
  }

  function readData() {
    var el = document.getElementById("dashboard-data");
    if (!el) return null;
    try {
      return JSON.parse(el.textContent);
    } catch (e) {
      console.error("ES Doctor: could not parse dashboard data", e);
      return null;
    }
  }

  // Render "no data" text into a chart card body when a series is empty.
  function emptyState(canvas, message) {
    var box = canvas.closest(".chart-box") || canvas.parentNode;
    box.innerHTML =
      '<div class="text-secondary small text-center py-5">' +
      (message || "No data available.") +
      "</div>";
  }

  function formatBytes(bytes) {
    if (bytes == null) return "—";
    var units = ["B", "KB", "MB", "GB", "TB", "PB"];
    var value = bytes;
    var i = 0;
    while (value >= 1024 && i < units.length - 1) {
      value /= 1024;
      i += 1;
    }
    return (i === 0 ? value : value.toFixed(1)) + " " + units[i];
  }

  function utilisationChart(canvasId, series, label) {
    var canvas = document.getElementById(canvasId);
    if (!canvas) return;
    if (!series || !series.labels || series.labels.length === 0) {
      emptyState(canvas, "No node data.");
      return;
    }
    var colors = series.values.map(usageColor);
    new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: series.labels,
        datasets: [
          {
            label: label,
            data: series.values,
            backgroundColor: colors,
            borderRadius: 4,
            maxBarThickness: 48,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                return label + ": " + ctx.parsed.y + "%";
              },
            },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            max: 100,
            ticks: { callback: function (v) { return v + "%"; } },
            grid: { color: COLORS.grid },
          },
          x: { grid: { display: false } },
        },
      },
    });
  }

  function indicesChart(canvasId, series) {
    var canvas = document.getElementById(canvasId);
    if (!canvas) return;
    if (!series || !series.labels || series.labels.length === 0) {
      emptyState(canvas, "No index data.");
      return;
    }
    new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: series.labels,
        datasets: [
          {
            label: "Store size",
            data: series.values,
            backgroundColor: COLORS.primary,
            borderRadius: 4,
            maxBarThickness: 28,
          },
        ],
      },
      options: {
        indexAxis: "y", // horizontal bars read better for long index names
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                var human =
                  series.human && series.human[ctx.dataIndex] != null
                    ? series.human[ctx.dataIndex]
                    : formatBytes(ctx.parsed.x);
                return "Store size: " + human;
              },
            },
          },
        },
        scales: {
          x: {
            beginAtZero: true,
            ticks: { callback: function (v) { return formatBytes(v); } },
            grid: { color: COLORS.grid },
          },
          y: { grid: { display: false } },
        },
      },
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (typeof Chart === "undefined") return;
    var data = readData();
    if (!data) return;
    utilisationChart("heapChart", data.heap, "Heap");
    utilisationChart("diskChart", data.disk, "Disk");
    indicesChart("indicesChart", data.indices);
  });
})();
