// OpenYAMM mod registry: search, tag filter and sort on the front page, live numbers, the full-size image viewer.
// Plain JavaScript; it loads nothing from other hosts. Likes and downloads come from the site's own stats.json.
(function () {
  "use strict";

  var root = metaContent("oy-root") || "./";
  var stats = {};

  function metaContent(name) {
    var element = document.querySelector('meta[name="' + name + '"]');
    return element ? element.getAttribute("content") : "";
  }

  function fetchJson(url) {
    return fetch(url, { credentials: "omit", referrerPolicy: "no-referrer", cache: "no-cache" })
      .then(function (response) { return response.ok ? response.json() : null; })
      .catch(function () { return null; });
  }

  function formatCount(value) {
    if (typeof value !== "number" || !isFinite(value)) return "\u2013";
    return value.toLocaleString("en");
  }

  function setStat(container, name, text) {
    container.querySelectorAll('[data-stat="' + name + '"]').forEach(function (element) {
      element.textContent = text;
    });
  }

  function applyStats() {
    document.querySelectorAll("[data-mod]").forEach(function (element) {
      var mod = stats[element.getAttribute("data-mod")] || {};
      ["likes", "downloads"].forEach(function (field) {
        if (typeof mod[field] !== "number") return;
        setStat(element, field, formatCount(mod[field]));
        element.setAttribute("data-" + field, String(mod[field]));
      });
    });
    if (cards.length) update();
  }

  function mergeStats(data, fields) {
    if (!data || typeof data.mods !== "object" || data.mods === null) return;
    Object.keys(data.mods).forEach(function (id) {
      var source = data.mods[id] || {};
      var target = stats[id] || (stats[id] = {});
      fields.forEach(function (field) {
        if (typeof source[field] === "number" && isFinite(source[field])) target[field] = source[field];
      });
    });
  }

  // Front page
  var cards = Array.prototype.slice.call(document.querySelectorAll(".card"));
  var grid = document.querySelector(".cards");
  var search = document.getElementById("search");
  var sort = document.getElementById("sort");
  var countLine = document.getElementById("count");
  var emptyLine = document.getElementById("empty");
  var activeTag = "";

  function count(card, field) {
    return Number(card.getAttribute("data-" + field)) || 0;
  }

  var comparators = {
    liked: function (a, b) { return count(b, "likes") - count(a, "likes") || count(b, "downloads") - count(a, "downloads"); },
    newest: function (a, b) { return (b.getAttribute("data-updated") || "").localeCompare(a.getAttribute("data-updated") || ""); },
    downloads: function (a, b) { return count(b, "downloads") - count(a, "downloads"); },
    name: function (a, b) { return a.getAttribute("data-name").localeCompare(b.getAttribute("data-name")); }
  };

  function update() {
    var words = (search.value || "").toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    cards.forEach(function (card) {
      var text = card.getAttribute("data-search");
      var tags = (card.getAttribute("data-tags") || "").split(" ");
      var visible = words.every(function (word) { return text.indexOf(word) !== -1; })
        && (!activeTag || tags.indexOf(activeTag) !== -1);
      card.hidden = !visible;
      if (visible) shown += 1;
    });
    var comparator = comparators[sort.value] || comparators.liked;
    // Example mods always come after the real ones.
    cards.slice().sort(function (a, b) {
      return count(a, "example") - count(b, "example") || comparator(a, b) || comparators.name(a, b);
    }).forEach(function (card) { grid.appendChild(card); });
    countLine.textContent = shown === 1 ? "1 mod" : shown + " mods";
    emptyLine.hidden = shown !== 0;
    var params = new URLSearchParams();
    if (search.value) params.set("q", search.value);
    if (activeTag) params.set("tag", activeTag);
    if (sort.value !== "liked") params.set("sort", sort.value);
    var query = params.toString();
    history.replaceState(null, "", query ? "?" + query : location.pathname);
  }

  if (cards.length && grid && search && sort) {
    var params = new URLSearchParams(location.search);
    search.value = params.get("q") || "";
    if (params.get("sort") && comparators[params.get("sort")]) sort.value = params.get("sort");
    activeTag = params.get("tag") || "";
    document.querySelectorAll("button.tag").forEach(function (button) {
      var tag = button.getAttribute("data-tag");
      button.setAttribute("aria-pressed", String(tag === activeTag));
      button.addEventListener("click", function () {
        activeTag = activeTag === tag || tag === "" ? "" : tag;
        document.querySelectorAll("button.tag").forEach(function (other) {
          other.setAttribute("aria-pressed", String(other.getAttribute("data-tag") === activeTag));
        });
        update();
      });
    });
    search.addEventListener("input", update);
    sort.addEventListener("change", update);
    update();
  }

  // Fresh numbers: stats.json is rebuilt daily and whenever likes or comments change; the page holds the numbers of
  // its own build until it arrives.
  fetchJson(root + "stats.json").then(function (data) {
    mergeStats(data, ["likes", "downloads"]);
    applyStats();
  });

  // The full-size image viewer of a mod's gallery.
  var shots = Array.prototype.slice.call(document.querySelectorAll("a.shot"));
  if (shots.length) {
    var box = document.createElement("div");
    box.className = "lightbox";
    box.hidden = true;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.innerHTML = '<img alt=""><p></p><button class="close" aria-label="Close">\u00d7</button>'
      + '<button class="prev" aria-label="Previous">\u2039</button><button class="next" aria-label="Next">\u203a</button>';
    document.body.appendChild(box);
    var image = box.querySelector("img");
    var caption = box.querySelector("p");
    var current = 0;

    var show = function (index) {
      current = (index + shots.length) % shots.length;
      image.src = shots[current].getAttribute("href");
      image.alt = shots[current].getAttribute("data-caption") || "";
      caption.textContent = shots[current].getAttribute("data-caption") || "";
      box.hidden = false;
      box.querySelector(".close").focus();
    };
    var close = function () {
      box.hidden = true;
      image.removeAttribute("src");
      shots[current].focus();
    };
    shots.forEach(function (shot, index) {
      shot.addEventListener("click", function (event) {
        event.preventDefault();
        show(index);
      });
    });
    box.querySelector(".close").addEventListener("click", close);
    box.querySelector(".prev").addEventListener("click", function () { show(current - 1); });
    box.querySelector(".next").addEventListener("click", function () { show(current + 1); });
    box.addEventListener("click", function (event) { if (event.target === box) close(); });
    document.addEventListener("keydown", function (event) {
      if (box.hidden) return;
      if (event.key === "Escape") close();
      if (event.key === "ArrowLeft") show(current - 1);
      if (event.key === "ArrowRight") show(current + 1);
    });
  }
})();
