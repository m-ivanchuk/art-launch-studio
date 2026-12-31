(() => {
  if (document.querySelector(".studio-bar[data-studio-nav]")) return;

  const pathname = window.location.pathname.replace(/\\/g, "/");
  const isHttp = window.location.protocol === "http:" || window.location.protocol === "https:";

  let activeKey = "hub";
  if (pathname.includes("/output/shorts/") || pathname.startsWith("/shorts")) activeKey = "shorts";
  else if (pathname.includes("/output/compilations/") || pathname.startsWith("/compilations")) activeKey = "compilations";
  else if (pathname.includes("/review") || pathname.endsWith("/pages/review.html")) activeKey = "review";
  else if (pathname.includes("/plan") || pathname.endsWith("/pages/plan.html")) activeKey = "plan";
  else if (pathname.includes("/sound")) activeKey = "sound";
  else if (pathname.includes("/widescreen")) activeKey = "widescreen";

  const NAV_ITEMS = [
    { key: "hub", label: "Hub", href: "/studio/hub.html" },
    { key: "review", label: "Review", href: "/review" },
    { key: "plan", label: "План", href: "/plan" },
    { key: "sound", label: "Звук", href: "/studio/sound.html" },
    { key: "widescreen", label: "16:9", href: "/studio/widescreen.html" },
    { key: "shorts", label: "Shorts", href: "/shorts" },
    { key: "compilations", label: "Компиляции", href: "/compilations" },
  ];

  const bar = document.createElement("header");
  bar.className = "studio-bar";
  bar.setAttribute("data-studio-nav", "");

  const inner = document.createElement("div");
  inner.className = "studio-bar-inner";

  const brandWrap = document.createElement("div");
  brandWrap.style.display = "inline-flex";
  brandWrap.style.alignItems = "center";
  brandWrap.style.gap = "8px";

  const brand = document.createElement("a");
  brand.className = "studio-brand";
  brand.href = "/studio/hub.html";
  brand.innerHTML = '<span class="studio-brand-mark" aria-hidden="true">AL</span><span>Art Launch Studio</span>';

  const projTag = document.createElement("span");
  projTag.className = "studio-project-tag";
  projTag.hidden = true;

  brandWrap.appendChild(brand);
  brandWrap.appendChild(projTag);

  const nav = document.createElement("nav");
  nav.className = "studio-nav";
  nav.setAttribute("aria-label", "Навигация студии");

  const menuBtn = document.createElement("button");
  menuBtn.type = "button";
  menuBtn.className = "studio-menu-btn";
  menuBtn.setAttribute("popovertarget", "studio-nav-menu");
  menuBtn.setAttribute("popovertargetaction", "toggle");
  menuBtn.setAttribute("aria-controls", "studio-nav-menu");
  menuBtn.innerHTML =
    '<svg class="studio-menu-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true">' +
    '<path d="M2.5 4h11M2.5 8h11M2.5 12h11"/></svg><span>Меню</span>';

  const list = document.createElement("ul");
  list.id = "studio-nav-menu";
  list.className = "studio-nav-list";
  list.setAttribute("popover", "auto");

  for (const item of NAV_ITEMS) {
    const li = document.createElement("li");
    const a = document.createElement("a");
    a.href = item.href;
    a.textContent = item.label;
    if (item.key === activeKey) a.setAttribute("aria-current", "page");
    li.appendChild(a);
    list.appendChild(li);
  }

  nav.appendChild(menuBtn);
  nav.appendChild(list);

  const status = document.createElement("div");
  status.className = "studio-status";
  status.title = isHttp ? "Проверка локального сервера студии" : "Открыто локально без сервера";
  status.innerHTML =
    '<span class="studio-status-dot" aria-hidden="true"></span><span class="studio-status-text">' +
    (isHttp ? "Studio" : "Offline") +
    "</span>";
  if (!isHttp) status.classList.add("is-offline");

  inner.appendChild(brandWrap);
  inner.appendChild(nav);
  inner.appendChild(status);
  bar.appendChild(inner);

  document.body.prepend(bar);
  document.body.classList.add("has-studio-nav");

  const CROSS_TARGETS = ["plan.html", "review.html", "index.html", "sound.html", "widescreen.html", "preview.html", "hub.html"];
  document.querySelectorAll("body > header:not(.studio-bar) a[href]").forEach((a) => {
    const href = (a.getAttribute("href") || "").toLowerCase();
    if (CROSS_TARGETS.some((t) => href.endsWith(t) || href.includes("/" + t))) {
      a.classList.add("studio-nav-hide");
    }
  });

  let lastWidth = 0;
  let measuringRaf = 0;

  function syncLayout() {
    const wasOpen = list.hasAttribute("popover") && list.matches(":popover-open");
    const currentWidth = bar.clientWidth;
    if (!bar.classList.contains("is-wide") && currentWidth <= lastWidth && lastWidth > 0) return;
    lastWidth = currentWidth;

    bar.classList.add("is-measuring");
    bar.classList.add("is-wide");
    list.removeAttribute("popover");

    const fits = inner.scrollWidth <= inner.clientWidth + 1;
    if (!fits) {
      bar.classList.remove("is-wide");
      list.setAttribute("popover", "auto");
      if (wasOpen && typeof list.showPopover === "function") {
        try { list.showPopover(); } catch {}
      }
    }

    if (measuringRaf) cancelAnimationFrame(measuringRaf);
    measuringRaf = requestAnimationFrame(() => bar.classList.remove("is-measuring"));
  }

  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(syncLayout);
    ro.observe(bar);
    ro.observe(list);
  }
  window.addEventListener("resize", syncLayout, { passive: true });
  syncLayout();
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      lastWidth = 0;
      syncLayout();
    });
  }

  window.addEventListener("studio:project-changed", (e) => {
    const name = e.detail && (e.detail.name || e.detail.slug);
    if (name) {
      projTag.textContent = name;
      projTag.hidden = false;
      lastWidth = 0;
      syncLayout();
    }
  });

  if (isHttp) {
    fetch("/api/hub/summary", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error("HTTP " + res.status))))
      .then((data) => {
        status.classList.remove("is-offline");
        status.classList.add("is-live");
        status.title = "Локальный сервер студии онлайн";
        const t = status.querySelector(".studio-status-text");
        if (t) t.textContent = "Live";
        if (data && data.project && data.project.name) {
          projTag.textContent = data.project.name;
          projTag.hidden = false;
          lastWidth = 0;
          syncLayout();
        }
      })
      .catch(() => {
        status.classList.remove("is-live");
        status.classList.add("is-offline");
        status.title = "Сервер не отвечает — запусти python3 studio.py";
        const t = status.querySelector(".studio-status-text");
        if (t) t.textContent = "Offline";
      });
  }
})();
