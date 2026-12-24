/* v1.0.19 设置页 / 状态徽标交互：纯 UI，不发起任何请求、不读写执行状态。
   - 设置分区跳转与高亮；高级设置入口（app.js 仍负责 #advancedModal 的开关）
   - meta 徽标简化为英文短名，点击查看完整名称，点别处 / 移开即收起 */
(function () {
  "use strict";
  var page = document.getElementById("aboutModal");
  if (!page) return;

  var nav = page.querySelectorAll(".settings-nav a");
  function activate(href) {
    Array.prototype.forEach.call(nav, function (a) {
      a.classList.toggle("active", a.getAttribute("href") === href);
    });
  }
  Array.prototype.forEach.call(nav, function (a) {
    a.addEventListener("click", function () { activate(a.getAttribute("href")); });
  });
  if (nav.length) activate(nav[0].getAttribute("href"));

  var adv = document.getElementById("btnAdvanced");
  if (adv) adv.addEventListener("click", function () { page.classList.add("hidden"); });
  var adv2 = document.getElementById("settingsOpenAdvanced");
  if (adv2) adv2.addEventListener("click", function () {
    if (adv) adv.click();
    else page.classList.add("hidden");
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && !page.classList.contains("hidden")) {
      var back = document.getElementById("btnCloseAbout");
      if (back) back.click();
    }
  });

  // ---------- meta 徽标：短名 + 点击展开全称 ----------
  var strip = document.getElementById("metaStrip");
  var pop = document.getElementById("metaPop");
  var tags = ["metaGuest", "metaSession"].map(function (id) { return document.getElementById(id); })
    .filter(Boolean);
  if (!strip || !pop || !tags.length || !window.MutationObserver) return;

  var guard = false;
  function shorten(tag) {
    var short = tag.dataset.short || "guest";
    var text = tag.textContent;
    if (text === short) return;
    tag.dataset.full = text;
    guard = true;
    tag.textContent = short;
    guard = false;
  }
  function closePop() {
    pop.classList.add("hidden");
    pop.textContent = "";
    pop.removeAttribute("data-owner");
  }
  tags.forEach(function (tag) {
    shorten(tag);
    new MutationObserver(function () { if (!guard) shorten(tag); })
      .observe(tag, { childList: true, characterData: true, subtree: true });
    tag.addEventListener("click", function (e) {
      e.stopPropagation();
      if (!pop.classList.contains("hidden") && pop.getAttribute("data-owner") === tag.id) {
        closePop(); return;
      }
      pop.textContent = tag.dataset.full || tag.dataset.short;
      pop.setAttribute("data-owner", tag.id);
      pop.classList.remove("hidden");
    });
  });
  document.addEventListener("click", function (e) {
    if (!pop.classList.contains("hidden") && !strip.contains(e.target)) closePop();
  });
  strip.addEventListener("mouseleave", closePop);
  window.addEventListener("scroll", closePop, true);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closePop(); });
})();
