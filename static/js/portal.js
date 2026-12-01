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
    if (e.key === "Escape") {
      _pendingConfirm = null;
      closeAllModals();
    }
  });

  // 0e. Reusable confirmation popup modal ([data-confirm="..."])
  let _pendingConfirm = null;
  function getConfirmModal() {
    let backdrop = document.getElementById("portalConfirmModal");
    if (backdrop) return backdrop;
    backdrop = document.createElement("div");
    backdrop.id = "portalConfirmModal";
    backdrop.className = "portal-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.innerHTML =
      '<div class="portal-modal">' +
        '<div class="portal-modal-header">' +
          '<div><h3 id="portalConfirmTitle" style="margin:0;font-size:15px">Confirm Action</h3></div>' +
          '<button type="button" class="modal-close-btn" data-confirm-cancel aria-label="Cancel">&times;</button>' +
        "</div>" +
        '<div class="portal-modal-body">' +
          '<p id="portalConfirmMsg" class="portal-confirm-msg"></p>' +
        "</div>" +
        '<div class="portal-modal-footer">' +
          '<button type="button" class="btn btn-sm" data-confirm-cancel>Cancel</button>' +
          '<button type="button" class="btn btn-primary btn-sm" id="portalConfirmProceed">Confirm</button>' +
        "</div>" +
      "</div>";
    document.body.appendChild(backdrop);
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop || e.target.closest("[data-confirm-cancel]")) {
        _pendingConfirm = null;
        backdrop.classList.remove("open");
        document.body.style.overflow = "";
      }
    });
    document.getElementById("portalConfirmProceed").addEventListener("click", function () {
      const pending = _pendingConfirm;
      _pendingConfirm = null;
      backdrop.classList.remove("open");
      document.body.style.overflow = "";
      if (!pending) return;
      const form = pending.form;
      const btn = pending.btn;
      form.dataset.confirmed = "1";
      if (form.requestSubmit) {
        btn ? form.requestSubmit(btn) : form.requestSubmit();
      } else {
        form.submit();
      }
    });
    return backdrop;
  }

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

  // 1. Confirmation prompt + automatic loading spinners on all form submissions
  document.addEventListener("submit", function (e) {
    const form = e.target;
    if (!form || form.dataset.noSpinner === "1") return;
    const btn = e.submitter || form.querySelector('button[type="submit"], input[type="submit"]');
    const confirmMsg = (btn && btn.dataset.confirm) || form.dataset.confirm;
    if (confirmMsg && form.dataset.confirmed !== "1") {
      e.preventDefault();
      const modal = getConfirmModal();
      document.getElementById("portalConfirmTitle").textContent =
        (btn && btn.dataset.confirmTitle) || form.dataset.confirmTitle || "Confirm Action";
      document.getElementById("portalConfirmMsg").textContent = confirmMsg;
      const proceedBtn = document.getElementById("portalConfirmProceed");
      const isDanger = (btn && btn.dataset.confirmDanger === "1") || form.dataset.confirmDanger === "1";
      proceedBtn.className = "btn btn-sm " + (isDanger ? "btn-danger" : "btn-primary");
      const label = (btn && btn.dataset.confirmLabel) || (btn ? btn.textContent.trim() : "");
      proceedBtn.textContent = label && label !== "×" ? label : "Confirm";
      _pendingConfirm = { form: form, btn: btn };
      modal.classList.add("open");
      document.body.style.overflow = "hidden";
      setTimeout(function () { proceedBtn.focus(); }, 50);
      return;
    }
    delete form.dataset.confirmed;
    form.querySelectorAll("[data-auto-comma]").forEach(function (inp) {
      inp.value = inp.value.replace(/,/g, "");
    });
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
        sel.dispatchEvent(new Event("change"));
        syncChips(sel);
      });
    });
    boundSelects.forEach(function (sel) {
      syncChips(sel);
      sel.addEventListener("change", function () { syncChips(sel); });
    });
  }

  // 4c. Type-to-search Category Combobox ([data-searchable-select])
  document.querySelectorAll("select[data-searchable-select]").forEach(function (sel) {
    if (sel.dataset.comboReady === "1") return;
    sel.dataset.comboReady = "1";

    const wrap = document.createElement("div");
    wrap.className = "combo-wrap";
    const input = document.createElement("input");
    input.type = "text";
    input.className = "combo-input";
    input.autocomplete = "off";
    input.placeholder = sel.dataset.searchPlaceholder || "Type to search...";
    input.setAttribute("aria-label", input.placeholder);

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "combo-toggle";
    clearBtn.setAttribute("aria-label", "Toggle category options");
    clearBtn.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="6 9 12 15 18 9"/></svg>';

    const list = document.createElement("div");
    list.className = "combo-list";

    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(input);
    wrap.appendChild(clearBtn);
    wrap.appendChild(list);
    sel.classList.add("combo-native-hidden");
    sel.tabIndex = -1;

    function getSelectedText() {
      const opt = sel.options[sel.selectedIndex];
      return opt ? opt.textContent.trim() : "";
    }
    input.value = getSelectedText();

    let flatButtons = [];
    let focusIdx = -1;

    function buildItems(query) {
      list.innerHTML = "";
      flatButtons = [];
      focusIdx = -1;
      const q = (query || "").trim().toLowerCase();

      function appendOpt(opt) {
        if (opt.disabled) return;
        const label = opt.textContent.trim();
        if (q && !label.toLowerCase().includes(q)) return;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "combo-opt" + (opt.value === sel.value ? " selected" : "");
        btn.textContent = label;
        btn.dataset.value = opt.value;
        btn.addEventListener("mousedown", function (e) {
          e.preventDefault();
          choose(opt.value, label);
        });
        list.appendChild(btn);
        flatButtons.push(btn);
      }

      Array.from(sel.children).forEach(function (child) {
        if (child.tagName === "OPTGROUP") {
          const matches = Array.from(child.children).filter(function (o) {
            return !o.disabled && (!q || o.textContent.toLowerCase().includes(q));
          });
          if (matches.length) {
            const grp = document.createElement("div");
            grp.className = "combo-group-label";
            grp.textContent = child.label;
            list.appendChild(grp);
            matches.forEach(appendOpt);
          }
        } else if (child.tagName === "OPTION") {
          appendOpt(child);
        }
      });

      if (!flatButtons.length) {
        const empty = document.createElement("div");
        empty.className = "combo-empty";
        empty.textContent = 'No matching category for "' + query + '"';
        list.appendChild(empty);
      }
    }

    function openList(filterQuery) {
      buildItems(filterQuery);
      wrap.classList.add("open");
    }

    function closeList(restoreText) {
      wrap.classList.remove("open");
      if (restoreText) input.value = getSelectedText();
    }

    function choose(val, label) {
      sel.value = val;
      input.value = label;
      closeList(false);
      sel.dispatchEvent(new Event("change"));
    }

    input.addEventListener("focus", function () {
      openList("");
      input.select();
    });
    input.addEventListener("click", function () {
      if (!wrap.classList.contains("open")) {
        openList("");
        input.select();
      }
    });
    input.addEventListener("input", function () {
      openList(input.value);
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (!wrap.classList.contains("open")) openList("");
        focusIdx = Math.min(flatButtons.length - 1, focusIdx + 1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        focusIdx = Math.max(0, focusIdx - 1);
      } else if (e.key === "Enter" && wrap.classList.contains("open")) {
        e.preventDefault();
        const target = flatButtons[focusIdx >= 0 ? focusIdx : 0];
        if (target) choose(target.dataset.value, target.textContent);
        return;
      } else if (e.key === "Escape") {
        closeList(true);
        return;
      } else {
        return;
      }
      flatButtons.forEach(function (b, idx) { b.classList.toggle("focused", idx === focusIdx); });
      if (flatButtons[focusIdx]) flatButtons[focusIdx].scrollIntoView({ block: "nearest" });
    });

    clearBtn.addEventListener("mousedown", function (e) {
      e.preventDefault();
      if (wrap.classList.contains("open")) {
        closeList(true);
      } else {
        input.focus();
      }
    });

    document.addEventListener("click", function (e) {
      if (!wrap.contains(e.target)) closeList(true);
    });

    sel.addEventListener("change", function () {
      input.value = getSelectedText();
    });
  });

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

  // 7. Noticeable UI feedback: ripple on key interactive controls, page-leave fade, KPI count-up
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!reduceMotion) {
    document.addEventListener("pointerdown", function (e) {
      const el = e.target.closest(".btn-primary, .quick-action-tile, .mobile-nav-link, .log-tab-btn");
      if (!el || el.disabled) return;
      const rect = el.getBoundingClientRect();
      const size = Math.max(rect.width, rect.height) * 1.4;
      const ripple = document.createElement("span");
      ripple.className = "portal-ripple";
      ripple.style.width = ripple.style.height = size + "px";
      ripple.style.left = (e.clientX - rect.left - size / 2) + "px";
      ripple.style.top = (e.clientY - rect.top - size / 2) + "px";
      el.appendChild(ripple);
      setTimeout(function () { ripple.remove(); }, 520);
    });

    document.addEventListener("click", function (e) {
      const link = e.target.closest("a[href]");
      if (!link || link.target === "_blank" || link.hasAttribute("data-loading-link") || link.hasAttribute("download")) return;
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const href = link.getAttribute("href") || "";
      if (!href || href.startsWith("#") || href.startsWith("javascript:") || href.endsWith("/pdf/") || href.endsWith("/xlsx/")) return;
      document.body.classList.add("page-leaving");
    });

    window.addEventListener("pageshow", function () {
      document.body.classList.remove("page-leaving");
    });

    if (!document.getElementById("return-form")) {
      document.querySelectorAll(".kpi-value").forEach(function (el) {
        if (el.children.length > 0) return;
        const txt = el.textContent.trim();
        const m = txt.match(/^([^\d\-]*)([\d,]+(?:\.\d+)?)(.*)$/);
        if (!m) return;
        const prefix = m[1], target = parseFloat(m[2].replace(/,/g, "")), suffix = m[3];
        if (!isFinite(target) || target === 0) return;
        const dec = (m[2].split(".")[1] || "").length;
        const duration = 480;
        const start = performance.now();
        function tick(now) {
          const t = Math.min(1, (now - start) / duration);
          const eased = 1 - Math.pow(1 - t, 3);
          const cur = target * eased;
          el.textContent = prefix + cur.toLocaleString("en-NG", { minimumFractionDigits: dec, maximumFractionDigits: dec }) + suffix;
          if (t < 1) requestAnimationFrame(tick);
        }
        requestAnimationFrame(tick);
      });
    }
  }

  // 8. Live status change & notification polling (15s interval while tab is visible)
  if (document.body.dataset.auth === "1") {
    const liveEl = document.querySelector("[data-live-return-id]");
    const liveReturnId = liveEl ? liveEl.dataset.liveReturnId : "";
    let knownStatus = liveEl ? liveEl.dataset.liveReturnStatus : "";
    let lastNotifId = null;
    let promptShown = false;

    function ensureToastStack() {
      let stack = document.querySelector(".toast-stack");
      if (!stack) {
        stack = document.createElement("ul");
        stack.className = "toast-stack no-print";
        stack.setAttribute("aria-live", "polite");
        document.body.appendChild(stack);
      }
      return stack;
    }

    function updateBellCount(count) {
      const btn = document.querySelector("[data-bell-toggle]");
      if (!btn) return;
      let badge = btn.querySelector(".bell-count");
      if (count > 0) {
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "bell-count";
          btn.appendChild(badge);
        }
        badge.textContent = String(count);
      } else if (badge) {
        badge.remove();
      }
    }

    function showLiveStatusBanner(statusDisplay) {
      if (promptShown) return;
      promptShown = true;
      const content = document.querySelector(".page-content");
      if (!content) return;
      const banner = document.createElement("div");
      banner.className = "live-update-banner no-print";
      banner.innerHTML =
        '<div><strong>Status updated:</strong> This return is now <strong></strong>.</div>' +
        '<button type="button" class="btn btn-primary btn-sm" data-live-reload>Reload page now</button>';
      banner.querySelector("strong:last-of-type").textContent = statusDisplay;
      banner.querySelector("[data-live-reload]").addEventListener("click", function () {
        window.location.reload();
      });
      content.prepend(banner);
      // Auto-reload smoothly if not on an editable return form with unsaved input
      const hasDirtyInput = document.getElementById("autosave-status") &&
        (document.getElementById("autosave-status").textContent || "").includes("Unsaved");
      if (!hasDirtyInput) {
        setTimeout(function () { window.location.reload(); }, 2800);
      }
    }

    function showNotificationToast(n) {
      const stack = ensureToastStack();
      const li = document.createElement("li");
      li.className = "toast info";
      li.innerHTML =
        '<div><strong style="display:block"></strong><span class="small"></span></div>' +
        '<button type="button" class="toast-close" aria-label="Dismiss">&times;</button>';
      li.querySelector("strong").textContent = n.title;
      li.querySelector("span").textContent = n.body || "";
      li.querySelector(".toast-close").addEventListener("click", function (e) {
        e.stopPropagation();
        li.remove();
      });
      if (n.link) {
        li.style.cursor = "pointer";
        li.addEventListener("click", function () { window.location.href = n.link; });
      }
      stack.appendChild(li);
      setTimeout(function () { li.remove(); }, 7000);
    }

    async function pollLiveStatus(isInitial) {
      if (document.hidden) return;
      try {
        const url = "/portal/live-status/" + (liveReturnId ? "?return_id=" + encodeURIComponent(liveReturnId) : "");
        const resp = await fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } });
        if (!resp.ok) return;
        const data = await resp.json();
        updateBellCount(data.unread_count || 0);
        if (liveReturnId && data.return_status && knownStatus && data.return_status !== knownStatus) {
          knownStatus = data.return_status;
          showLiveStatusBanner(data.return_status_display || data.return_status);
        }
        if (data.latest && data.latest.id) {
          if (!isInitial && lastNotifId !== null && data.latest.id !== lastNotifId) {
            showNotificationToast(data.latest);
          }
          lastNotifId = data.latest.id;
        } else if (isInitial) {
          lastNotifId = 0;
        }
      } catch (_) {}
    }

    pollLiveStatus(true);
    setInterval(function () { pollLiveStatus(false); }, 15000);
  }
})();
