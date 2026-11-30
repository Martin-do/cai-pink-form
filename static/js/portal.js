(function () {
  // 0. Theme persistence (light / dark) + smooth transition + chart sync
  const root = document.documentElement;
  const savedTheme = localStorage.getItem("cai_theme");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const initialTheme = savedTheme || (prefersDark ? "dark" : "light");
  root.setAttribute("data-theme", initialTheme);

  function updateThemeIcons(theme) {
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      btn.setAttribute("aria-label", theme === "dark" ? "Switch to light mode" : "Switch to dark mode");
      btn.title = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
      const sun = btn.querySelector("[data-icon-sun]");
      const moon = btn.querySelector("[data-icon-moon]");
      if (sun) sun.style.display = theme === "dark" ? "block" : "none";
      if (moon) moon.style.display = theme === "dark" ? "none" : "block";
    });
  }
  updateThemeIcons(initialTheme);

  document.addEventListener("click", function (e) {
    const tbtn = e.target.closest("[data-theme-toggle]");
    if (!tbtn) return;
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    localStorage.setItem("cai_theme", next);
    updateThemeIcons(next);
    window.dispatchEvent(new CustomEvent("themechange", { detail: { theme: next } }));
  });

  // 0b. Notification bell dropdown
  const bellBtn = document.querySelector("[data-bell-toggle]");
  const bellMenu = document.querySelector("[data-bell-menu]");
  if (bellBtn && bellMenu) {
    bellBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      bellMenu.classList.toggle("open");
    });
    document.addEventListener("click", function (e) {
      if (!e.target.closest(".bell-wrap")) bellMenu.classList.remove("open");
    });
  }

  // 0d. Reusable popup modal ([data-modal-open="#id"], [data-modal-close])
  function closeAllModals() {
    document.querySelectorAll(".portal-modal-backdrop.open").forEach(function (m) {
      m.classList.remove("open");
    });
    document.body.style.overflow = "";
  }
  document.addEventListener("click", function (e) {
    const openBtn = e.target.closest("[data-modal-open]");
    if (openBtn) {
      const target = document.querySelector(openBtn.dataset.modalOpen);
      if (target) {
        target.classList.add("open");
        document.body.style.overflow = "hidden";
        const firstInput = target.querySelector("input:not([type=hidden]), select, textarea");
        if (firstInput) setTimeout(function () { firstInput.focus(); }, 60);
      }
      return;
    }
    if (e.target.closest("[data-modal-close]") || e.target.classList.contains("portal-modal-backdrop")) {
      closeAllModals();
    }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeAllModals();
  });

  // 0c. Auto-comma formatting for amount inputs ([data-auto-comma])
  document.querySelectorAll("[data-auto-comma]").forEach(function (inp) {
    inp.addEventListener("input", function () {
      const raw = this.value.replace(/[^0-9.]/g, "");
      if (!raw) { this.value = ""; return; }
      const parts = raw.split(".");
      parts[0] = Number(parts[0]).toLocaleString("en-NG");
      this.value = parts.length > 1 ? parts[0] + "." + parts[1].slice(0, 2) : parts[0];
    });
  });

  // 1. Automatic loading spinners on all form submissions
  document.addEventListener("submit", function (e) {
    const form = e.target;
    if (!form || form.dataset.noSpinner === "1") return;
    form.querySelectorAll("[data-auto-comma]").forEach(function (inp) {
      inp.value = inp.value.replace(/,/g, "");
    });
    const btn = e.submitter || form.querySelector('button[type="submit"], input[type="submit"]');
    if (!btn || btn.classList.contains("is-loading")) return;

    if (!btn.dataset.origHtml && btn.tagName === "BUTTON") {
      btn.dataset.origHtml = btn.innerHTML;
    }

    if (btn.name && !form.querySelector('input[type="hidden"][data-submit-clone="1"]')) {
      const hidden = document.createElement("input");
      hidden.type = "hidden";
      hidden.name = btn.name;
      hidden.value = btn.value;
      hidden.dataset.submitClone = "1";
      form.appendChild(hidden);
    }

    btn.classList.add("is-loading");
    const label = btn.dataset.loadingText || btn.textContent.trim() || "Working...";
    if (btn.tagName === "BUTTON") {
      btn.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span><span>' + label + "</span>";
    }
    btn.disabled = true;
  });

  // Loading spinner for heavy navigation / export links opted in via data-loading-link
  document.addEventListener("click", function (e) {
    const link = e.target.closest("a[data-loading-link]");
    if (!link || link.classList.contains("is-loading")) return;
    if (!link.dataset.origHtml) link.dataset.origHtml = link.innerHTML;
    link.classList.add("is-loading");
    const label = link.dataset.loadingText || link.textContent.trim();
    link.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span><span>' + label + "</span>";
  });

  // Reset spinner states if user hits browser Back button (bfcache restore)
  window.addEventListener("pageshow", function () {
    document.querySelectorAll(".is-loading").forEach(function (el) {
      el.classList.remove("is-loading");
      el.disabled = false;
      if (el.dataset.origHtml) el.innerHTML = el.dataset.origHtml;
    });
    document.querySelectorAll('input[type="hidden"][data-submit-clone="1"]').forEach(function (h) {
      h.remove();
    });
  });

  // 2. Mobile sidebar drawer
  const menuBtn = document.querySelector("[data-sidebar-toggle]");
  const backdrop = document.querySelector("[data-sidebar-backdrop]");
  function closeSidebar() {
    document.body.classList.remove("sidebar-open");
  }
  if (menuBtn) {
    menuBtn.addEventListener("click", function () {
      document.body.classList.toggle("sidebar-open");
    });
  }
  if (backdrop) backdrop.addEventListener("click", closeSidebar);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeSidebar();
  });

  // 3. Password visibility toggle
  document.querySelectorAll("[data-pw-toggle]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const inp = btn.parentElement.querySelector("input");
      if (!inp) return;
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
    });
  });

  // 4. Instant client-side table & mobile card filtering (data-table-search="#table-id, #mobile-list")
  document.querySelectorAll("[data-table-search]").forEach(function (inp) {
    const targets = document.querySelectorAll(inp.dataset.tableSearch);
    if (!targets.length) return;
    inp.addEventListener("input", function () {
      const q = inp.value.trim().toLowerCase();
      targets.forEach(function (target) {
        target.querySelectorAll("tbody tr[data-searchable], [data-searchable]:not(tr)").forEach(function (row) {
          const text = (row.dataset.searchable || row.textContent).toLowerCase();
          row.style.display = !q || text.includes(q) ? "" : "none";
        });
      });
    });
  });

  // 4b. Smart suggestion chip synchronization ([data-chip-target][data-chip-value])
  const chipBtns = document.querySelectorAll("[data-chip-target][data-chip-value]");
  if (chipBtns.length) {
    const boundSelects = new Set();
    function syncChips(sel) {
      chipBtns.forEach(function (btn) {
        if (document.querySelector(btn.dataset.chipTarget) === sel) {
          btn.classList.toggle("active", btn.dataset.chipValue === sel.value);
        }
      });
    }
    chipBtns.forEach(function (btn) {
      const sel = document.querySelector(btn.dataset.chipTarget);
      if (!sel) return;
      boundSelects.add(sel);
      btn.addEventListener("click", function () {
        sel.value = btn.dataset.chipValue;
        syncChips(sel);
      });
    });
    boundSelects.forEach(function (sel) {
      syncChips(sel);
      sel.addEventListener("change", function () { syncChips(sel); });
    });
  }

  // 5. Floating toast dismissal + gentle auto-fade for success/info toasts
  document.querySelectorAll("[data-toast-close]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const toast = btn.closest(".toast");
      if (toast) toast.remove();
    });
  });
  document.querySelectorAll(".toast.success, .toast.info").forEach(function (toast) {
    setTimeout(function () {
      toast.style.transition = "opacity .35s ease, transform .35s ease";
      toast.style.opacity = "0";
      toast.style.transform = "translateY(-6px)";
      setTimeout(function () { toast.remove(); }, 360);
    }, 6000);
  });

  // 6. Auth background slideshow (auto-activates when 2+ slides are present)
  document.querySelectorAll("[data-auth-slideshow]").forEach(function (wrap) {
    const slides = wrap.querySelectorAll(".auth-slide");
    if (slides.length < 2) return;
    let idx = 0;
    setInterval(function () {
      slides[idx].classList.remove("active");
      idx = (idx + 1) % slides.length;
      slides[idx].classList.add("active");
    }, 8000);
  });
})();
