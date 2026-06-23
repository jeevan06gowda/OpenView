// OpenView - generic client-side table controller.
//
// Progressive enhancement for server-rendered tables. All rows are already in
// the DOM, so sorting / filtering / searching / paging never re-fetch data.
//
// Markup contract (a wrapper element with class "js-data-table"):
//   data-sort-key   initial sort column (matches a th[data-sort-key])
//   data-sort-dir   "asc" | "desc" (default "asc")
//   data-default-page-size  enables pagination (number); "all" allowed
//
//   table[data-role="table"]                 the table to control
//   th[data-sort-key="..."]                  sortable header
//     th[data-sort-type="num"]               -> numeric sort (else text)
//     span[data-role="sort-icon"]            -> gets the ↑ / ↓ indicator
//   tr[data-<key>="..."]                     raw sortable value per column
//   tr[data-search="..."]                    lowercased text for the search box
//   tr[data-filter-tokens="a b c"]           tokens for the quick filters
//
// Optional controls (queried within the wrapper):
//   input[data-role="search"]
//   select[data-role="page-size"]   (option values: 10/20/.../"all")
//   button[data-role="toggle"]      (expand/collapse all)
//   button[data-role="filter"][data-filter="all|data|master|..."]
//   ul[data-role="pagination"], [data-role="summary"], [data-role="empty"]

(function () {
  "use strict";

  function controller(root) {
    var table = root.querySelector('[data-role="table"]');
    if (!table || !table.tBodies.length) return;

    var tbody = table.tBodies[0];
    var allRows = Array.prototype.slice.call(tbody.rows);
    var headers = Array.prototype.slice.call(
      table.querySelectorAll("th[data-sort-key]")
    );
    var numericByKey = {};
    headers.forEach(function (th) {
      numericByKey[th.getAttribute("data-sort-key")] =
        th.getAttribute("data-sort-type") === "num";
    });

    var searchInput = root.querySelector('[data-role="search"]');
    var pageSizeSelect = root.querySelector('[data-role="page-size"]');
    var toggleBtn = root.querySelector('[data-role="toggle"]');
    var toggleLabel = root.querySelector('[data-role="toggle-label"]');
    var toggleIcon = root.querySelector('[data-role="toggle-icon"]');
    var pagination = root.querySelector('[data-role="pagination"]');
    var summary = root.querySelector('[data-role="summary"]');
    var emptyMsg = root.querySelector('[data-role="empty"]');
    var filterButtons = Array.prototype.slice.call(
      root.querySelectorAll('[data-role="filter"]')
    );

    var ALL = Infinity;
    var paginated = root.hasAttribute("data-default-page-size");
    var rawDefault = root.getAttribute("data-default-page-size");
    var defaultPageSize =
      rawDefault === "all" ? ALL : parseInt(rawDefault, 10) || 10;

    var state = {
      pageSize: paginated ? defaultPageSize : ALL,
      page: 1,
      search: "",
      sortKey: root.getAttribute("data-sort-key") || null,
      sortDir: root.getAttribute("data-sort-dir") === "asc" ? "asc" : "desc",
      filters: [], // active quick filters (empty => all)
    };

    // --- pipeline -----------------------------------------------------------

    function applyFilters(rows) {
      if (!state.filters.length) return rows;
      return rows.filter(function (row) {
        var tokens = (row.getAttribute("data-filter-tokens") || "").split(/\s+/);
        for (var i = 0; i < state.filters.length; i++) {
          if (tokens.indexOf(state.filters[i]) !== -1) return true;
        }
        return false;
      });
    }

    function applySearch(rows) {
      var q = state.search.trim().toLowerCase();
      if (!q) return rows;
      return rows.filter(function (row) {
        return (row.getAttribute("data-search") || "").indexOf(q) !== -1;
      });
    }

    function sortRows(rows) {
      if (!state.sortKey) return rows;
      var key = state.sortKey;
      var numeric = !!numericByKey[key];
      var dir = state.sortDir === "asc" ? 1 : -1;
      return rows.sort(function (a, b) {
        var av = a.getAttribute("data-" + key) || "";
        var bv = b.getAttribute("data-" + key) || "";
        if (numeric) {
          var an = parseFloat(av);
          var bn = parseFloat(bv);
          if (isNaN(an)) an = -Infinity;
          if (isNaN(bn)) bn = -Infinity;
          if (an === bn) return 0;
          return an < bn ? -dir : dir;
        }
        return av.toLowerCase().localeCompare(bv.toLowerCase()) * dir;
      });
    }

    // --- rendering ----------------------------------------------------------

    function render() {
      var rows = sortRows(applySearch(applyFilters(allRows.slice())));
      var total = rows.length;

      var size = state.pageSize === ALL ? total || 1 : state.pageSize;
      var pageCount = Math.max(1, Math.ceil(total / size));
      if (state.page > pageCount) state.page = pageCount;
      if (state.page < 1) state.page = 1;

      var start = state.pageSize === ALL ? 0 : (state.page - 1) * state.pageSize;
      var end =
        state.pageSize === ALL ? total : Math.min(total, start + state.pageSize);

      allRows.forEach(function (row) {
        row.style.display = "none";
      });
      rows.forEach(function (row) {
        tbody.appendChild(row);
      });
      for (var i = start; i < end; i++) {
        rows[i].style.display = "";
      }

      if (summary) {
        summary.textContent =
          total === 0 ? "" : "Showing " + (start + 1) + "\u2013" + end + " of " + total;
      }
      if (emptyMsg) emptyMsg.classList.toggle("d-none", total !== 0);

      renderPagination(pageCount);
      updateToggle();
      updateSortIndicators();
    }

    function makePageItem(label, page, opts) {
      opts = opts || {};
      var li = document.createElement("li");
      li.className = "page-item";
      if (opts.disabled) li.className += " disabled";
      if (opts.active) li.className += " active";
      var a = document.createElement(opts.disabled ? "span" : "a");
      a.className = "page-link";
      a.innerHTML = label;
      if (!opts.disabled) {
        a.href = "#";
        if (opts.ariaLabel) a.setAttribute("aria-label", opts.ariaLabel);
        a.addEventListener("click", function (e) {
          e.preventDefault();
          state.page = page;
          render();
        });
      }
      if (opts.active) a.setAttribute("aria-current", "page");
      li.appendChild(a);
      return li;
    }

    function pageWindow(pageCount) {
      var pages = [];
      var current = state.page;
      var lo = Math.max(2, current - 1);
      var hi = Math.min(pageCount - 1, current + 1);
      pages.push(1);
      if (lo > 2) pages.push("ellipsis");
      for (var p = lo; p <= hi; p++) pages.push(p);
      if (hi < pageCount - 1) pages.push("ellipsis");
      if (pageCount > 1) pages.push(pageCount);
      return pages;
    }

    function renderPagination(pageCount) {
      if (!pagination) return;
      pagination.innerHTML = "";
      if (state.pageSize === ALL || pageCount <= 1) {
        pagination.classList.add("d-none");
        return;
      }
      pagination.classList.remove("d-none");
      pagination.appendChild(
        makePageItem("&laquo;", state.page - 1, {
          disabled: state.page <= 1,
          ariaLabel: "Previous page",
        })
      );
      pageWindow(pageCount).forEach(function (entry) {
        if (entry === "ellipsis") {
          pagination.appendChild(makePageItem("&hellip;", 0, { disabled: true }));
        } else {
          pagination.appendChild(
            makePageItem(String(entry), entry, { active: entry === state.page })
          );
        }
      });
      pagination.appendChild(
        makePageItem("&raquo;", state.page + 1, {
          disabled: state.page >= pageCount,
          ariaLabel: "Next page",
        })
      );
    }

    function updateToggle() {
      if (!toggleBtn) return;
      var expanded = state.pageSize === ALL;
      toggleBtn.setAttribute("aria-expanded", expanded ? "true" : "false");
      if (toggleLabel) toggleLabel.textContent = expanded ? "Collapse" : "Expand all";
      if (toggleIcon) {
        toggleIcon.className =
          (expanded ? "bi bi-arrows-collapse" : "bi bi-arrows-expand") + " me-1";
      }
    }

    function updateSortIndicators() {
      headers.forEach(function (th) {
        var icon = th.querySelector('[data-role="sort-icon"]');
        var active = th.getAttribute("data-sort-key") === state.sortKey;
        if (active) {
          th.setAttribute(
            "aria-sort",
            state.sortDir === "asc" ? "ascending" : "descending"
          );
        } else {
          th.removeAttribute("aria-sort");
        }
        if (!icon) return;
        if (active) {
          icon.className =
            "bi small ms-1 " +
            (state.sortDir === "asc" ? "bi-caret-up-fill" : "bi-caret-down-fill");
        } else {
          icon.className = "bi bi-arrow-down-up small ms-1 opacity-25";
        }
      });
    }

    function updateFilterButtons() {
      filterButtons.forEach(function (btn) {
        var f = btn.getAttribute("data-filter");
        var active = f === "all" ? state.filters.length === 0 : state.filters.indexOf(f) !== -1;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }

    // --- events -------------------------------------------------------------

    if (searchInput) {
      searchInput.addEventListener("input", function () {
        state.search = searchInput.value;
        state.page = 1;
        render();
      });
    }

    if (pageSizeSelect) {
      pageSizeSelect.addEventListener("change", function () {
        var val = pageSizeSelect.value;
        state.pageSize = val === "all" ? ALL : parseInt(val, 10) || defaultPageSize;
        state.page = 1;
        render();
      });
    }

    if (toggleBtn) {
      toggleBtn.addEventListener("click", function () {
        state.pageSize = state.pageSize === ALL ? defaultPageSize : ALL;
        if (pageSizeSelect) {
          pageSizeSelect.value =
            state.pageSize === ALL ? "all" : String(state.pageSize);
        }
        state.page = 1;
        render();
      });
    }

    headers.forEach(function (th) {
      th.addEventListener("click", function () {
        var key = th.getAttribute("data-sort-key");
        if (state.sortKey === key) {
          state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
        } else {
          state.sortKey = key;
          state.sortDir = numericByKey[key] ? "desc" : "asc";
        }
        state.page = 1;
        render();
      });
    });

    filterButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var f = btn.getAttribute("data-filter");
        if (f === "all") {
          state.filters = [];
        } else {
          var idx = state.filters.indexOf(f);
          if (idx === -1) state.filters.push(f);
          else state.filters.splice(idx, 1);
        }
        state.page = 1;
        updateFilterButtons();
        render();
      });
    });

    updateFilterButtons();
    render();
  }

  document.addEventListener("DOMContentLoaded", function () {
    var roots = document.querySelectorAll(".js-data-table");
    Array.prototype.forEach.call(roots, controller);
  });
})();
