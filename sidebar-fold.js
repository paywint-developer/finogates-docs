// Smooth open and close for the foldable sidebar groups.
// Mintlify adds or removes a group's list at once; this slides it instead.
// It only acts on `li[data-title] > button[aria-expanded] + ul`. If Mintlify changes
// that markup, the script does nothing and groups still fold, without the animation.
(function () {
  if (window.__fgSidebarFold) return;
  window.__fgSidebarFold = true;

  var OPEN_MS = 140;
  var CLOSE_MS = 110;
  var EASE = "cubic-bezier(0.2, 0, 0, 1)";
  var reduce = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;

  function still() {
    return !!(reduce && reduce.matches) || !Element.prototype.animate;
  }

  function isGroupList(el) {
    var btn = el && el.previousElementSibling;
    return (
      el.nodeType === 1 &&
      el.tagName === "UL" &&
      btn &&
      btn.tagName === "BUTTON" &&
      btn.hasAttribute("aria-expanded") &&
      btn.parentElement &&
      btn.parentElement.hasAttribute("data-title")
    );
  }

  // Opening: Mintlify adds the list; grow it from 0 to its height.
  function slideOpen(ul) {
    if (still()) return;
    var height = ul.scrollHeight;
    if (!height) return;
    ul.style.overflow = "hidden";
    var anim = ul.animate(
      [
        { height: "0px", opacity: 0 },
        { height: height + "px", opacity: 1 },
      ],
      { duration: OPEN_MS, easing: EASE }
    );
    anim.onfinish = anim.oncancel = function () {
      ul.style.overflow = "";
    };
  }

  new MutationObserver(function (records) {
    for (var i = 0; i < records.length; i++) {
      var added = records[i].addedNodes;
      for (var j = 0; j < added.length; j++) {
        if (isGroupList(added[j])) slideOpen(added[j]);
      }
    }
  }).observe(document.documentElement, { childList: true, subtree: true });

  // Closing: shrink the list first, then let Mintlify fold the group.
  document.addEventListener(
    "click",
    function (event) {
      if (still() || !event.target || !event.target.closest) return;
      var btn = event.target.closest('li[data-title] > button[aria-expanded="true"]');
      if (!btn || btn.__fgClosing) return;
      var ul = btn.nextElementSibling;
      if (!ul || !isGroupList(ul)) return;

      event.preventDefault();
      event.stopPropagation();
      btn.__fgClosing = true;
      ul.style.overflow = "hidden";
      var anim = ul.animate(
        [
          { height: ul.offsetHeight + "px", opacity: 1 },
          { height: "0px", opacity: 0 },
        ],
        { duration: CLOSE_MS, easing: EASE, fill: "forwards" }
      );
      anim.onfinish = function () {
        btn.click(); // the real toggle
        btn.__fgClosing = false;
        // If the click did not fold the group (e.g. it only opened the group's
        // overview page), show the list again rather than leave it at height 0.
        setTimeout(function () {
          if (ul.isConnected) {
            anim.cancel();
            ul.style.overflow = "";
          }
        }, 60);
      };
    },
    true
  );
})();
