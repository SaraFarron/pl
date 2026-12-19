// In-memory cache for boosted page navigation, and hover prefetch for links
// marked `data-prefetch`.
//
// Pages are kept as HTML text in this tab only, so a reload empties the cache.
// An entry expires after TTL_MS. Any change sent through htmx (a POST, PUT or
// DELETE, sign-in and sign-out included) empties the whole cache.

(() => {
  const TTL_MS = 60_000;
  const MAX_PAGES = 20;
  const HOVER_DELAY_MS = 100;
  const PAGE_RADIUS = 3;

  const pages = new Map(); // keyOf(url) -> { html, title, time }
  const requests = new WeakMap(); // htmx xhr -> generation when it was sent
  const inflight = new Set();
  // Bumped on every change, so a response that was slow to arrive cannot refill the cache.
  let generation = 0;
  let hoverTimer = null;

  const absolute = (path) => new URL(path, location.href).href;

  // The first page may be written with or without `page=1`, so both share one entry.
  function keyOf(path) {
    const url = new URL(path, location.href);
    if (url.searchParams.get("page") === "1") url.searchParams.delete("page");
    return url.href;
  }

  // Splits a URL into its page number and the rest, so the pages of one list compare equal.
  function pageParts(url) {
    const parsed = new URL(url);
    const page = Number(parsed.searchParams.get("page") ?? 1);
    parsed.searchParams.delete("page");
    return { list: parsed.href, page };
  }

  function fresh(url) {
    const page = pages.get(url);
    if (!page) return null;
    if (Date.now() - page.time > TTL_MS) {
      pages.delete(url);
      return null;
    }
    // Re-insert so the Map's order tracks recency for eviction.
    pages.delete(url);
    pages.set(url, page);
    return page;
  }

  function remember(url, html, gen) {
    if (gen !== generation) return;
    const title = new DOMParser().parseFromString(html, "text/html").title;
    pages.delete(url);
    pages.set(url, { html, title, time: Date.now() });
    while (pages.size > MAX_PAGES) pages.delete(pages.keys().next().value);
  }

  function forget() {
    generation += 1;
    pages.clear();
  }

  // Drops the pages of the list on screen that are too far from the current page.
  function prune() {
    const here = pageParts(location.href);
    for (const url of pages.keys()) {
      const there = pageParts(url);
      if (there.list === here.list && Math.abs(there.page - here.page) > PAGE_RADIUS) {
        pages.delete(url);
      }
    }
  }

  function prefetch(url) {
    if (inflight.has(url) || fresh(url)) return;
    const gen = generation;
    inflight.add(url);
    // Send the headers a boosted click sends, so the cached response is the one a click gets.
    fetch(url, { headers: { "HX-Request": "true", "HX-Boosted": "true" } })
      .then((response) => (response.ok && !response.redirected ? response.text() : null))
      .then((html) => {
        if (html !== null) remember(url, html, gen);
      })
      // A failed prefetch only means the click fetches the page as before.
      .catch(() => {})
      .finally(() => inflight.delete(url));
  }

  document.addEventListener("pointerover", (evt) => {
    const link = evt.target.closest("a[data-prefetch]");
    if (!link) return;
    clearTimeout(hoverTimer);
    hoverTimer = setTimeout(() => prefetch(keyOf(link.href)), HOVER_DELAY_MS);
  });

  document.addEventListener("pointerout", (evt) => {
    if (evt.target.closest("a[data-prefetch]")) clearTimeout(hoverTimer);
  });

  document.addEventListener("htmx:beforeRequest", (evt) => {
    const { boosted, requestConfig, pathInfo, xhr } = evt.detail;
    if (requestConfig.verb !== "get") {
      forget();
      return;
    }
    if (!boosted) return;

    const target = absolute(pathInfo.finalRequestPath);
    const page = fresh(keyOf(target));
    if (page) {
      // Show the cached page the way htmx shows a boosted response.
      evt.preventDefault();
      if (htmx.config.historyEnabled) history.pushState({ htmx: true }, "", target);
      htmx.swap(document.body, page.html, { swapStyle: "innerHTML" }, { title: page.title });
      if (htmx.config.scrollIntoViewOnBoost) window.scrollTo(0, 0);
      return;
    }
    requests.set(xhr, generation);
  });

  document.addEventListener("htmx:afterRequest", (evt) => {
    const { boosted, requestConfig, pathInfo, xhr } = evt.detail;
    if (!boosted || requestConfig.verb !== "get" || xhr.status !== 200) return;
    const url = keyOf(pathInfo.finalRequestPath);
    // A redirected response is not the page this URL shows, so it is not kept.
    if (keyOf(xhr.responseURL) !== url) return;
    remember(url, xhr.responseText, requests.get(xhr));
  });

  document.addEventListener("htmx:afterSettle", prune);
})();
