/* uBur — лента монтажа: сверху вся запись, ниже увеличенное окно. Щелчок по окну переносит курсор в Premiere. */
(function () {
  "use strict";
  var PEOPLE = ["#F25C19", "#FED800", "#2EC4B6", "#9B7BFF", "#5AA9FF", "#FF6FA8", "#8BD450", "#C9A27A"], WIDE = "#6d6d79";

  function tc(t) {
    t = Math.max(0, Math.round(t));
    var h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60, s = t % 60, z = function (n) { return (n < 10 ? "0" : "") + n; };
    return h ? h + ":" + z(m) + ":" + z(s) : m + ":" + z(s);
  }

  function makeStrip(big, small, opts) {
    // big — увеличенное окно, small — вся запись; opts: { onGo(t), onHover(text) }
    var view = null, cams = {}, dur = 1, at = 0, span = 75, drag = null;

    function fit(c) {
      var r = window.devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight;
      if (c.width !== Math.round(w * r) || c.height !== Math.round(h * r)) { c.width = Math.round(w * r); c.height = Math.round(h * r); }
      var g = c.getContext("2d");
      g.setTransform(r, 0, 0, r, 0, 0);
      g.clearRect(0, 0, w, h);
      return { g: g, w: w, h: h };
    }
    function colorOf(s) {
      if (!s[2]) return "#000";
      var c = cams["V" + s[2]];
      return !c || c.wide ? WIDE : PEOPLE[(c.all ? Math.max(0, s[4]) : c.who[0] || 0) % PEOPLE.length];
    }
    function box(g, x, y, w, h, r) {
      r = Math.min(r, w / 2, h / 2);
      g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r);
      g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath();
    }

    function drawSmall() {
      var f = fit(small), g = f.g, n = view.lanes.length, hh = (f.h - 4) / Math.max(1, n);
      for (var k = 0; k < n; k++) {
        g.fillStyle = PEOPLE[k % PEOPLE.length];
        var bins = new Float32Array(Math.ceil(f.w)), L = view.lanes[k], i, a, b, x;
        for (i = 0; i < L.length; i++) {
          a = L[i][0] / dur * f.w; b = L[i][1] / dur * f.w;
          for (x = Math.floor(a); x < b; x++) bins[x] += Math.max(0, Math.min(b, x + 1) - Math.max(a, x));
        }
        for (x = 0; x < bins.length; x++) if (bins[x] > 0.02) { g.globalAlpha = 0.2 + 0.8 * Math.min(1, bins[x]); g.fillRect(x, 2 + k * hh, 1, Math.max(1, hh - 1)); }
        g.globalAlpha = 1;
      }
      (view.checks || []).forEach(function (c) { if (c.level < 2) { g.fillStyle = "#fff"; g.fillRect(c.t0 / dur * f.w - 0.5, 0, 1.5, f.h); } });
      if (view.used) {                                                  // мультикам: чего нет на таймлайне — в тень
        g.fillStyle = "rgba(13,13,16,.78)"; x = 0;
        view.used.concat([[dur, dur]]).forEach(function (u) { if (u[0] / dur * f.w > x) g.fillRect(x, 0, u[0] / dur * f.w - x, f.h); x = Math.max(x, u[1] / dur * f.w); });
      }
      var x0 = at / dur * f.w, w = Math.max(5, span / dur * f.w);
      g.fillStyle = "rgba(13,13,16,.4)"; g.fillRect(0, 0, x0, f.h); g.fillRect(x0 + w, 0, f.w, f.h);
      g.strokeStyle = "#ececef"; g.lineWidth = 1.5; box(g, x0 + 0.75, 0.75, w - 1.5, f.h - 1.5, 3); g.stroke();
    }

    function drawBig() {
      var f = fit(big), g = f.g, n = view.lanes.length, px = f.w / span, top = 15, sh = 30, ly = top + sh + 5, lh = Math.min(8, (f.h - ly) / Math.max(1, n) - 2);
      var step = [5, 10, 15, 30, 60, 120, 300].filter(function (s) { return s * px > 52; })[0] || 600, t, i, x;
      g.font = "10px 'SF Mono',Consolas,monospace"; g.textBaseline = "alphabetic"; g.fillStyle = "#5d5d66";
      for (t = Math.ceil(at / step) * step; t < at + span; t += step) { x = (t - at) * px; g.fillRect(x, 11, 1, 3); if (x < f.w - 28) g.fillText(tc(t), x + 3, 10); }
      g.font = "600 10.5px -apple-system,'Segoe UI',sans-serif"; g.textBaseline = "middle";
      view.shots.forEach(function (s) {
        if (s[1] < at || s[0] > at + span) return;
        var a = (s[0] - at) * px, w = Math.max(1, (s[1] - s[0]) * px - 1.5), col = colorOf(s), react = s[3] === "reaction";
        g.fillStyle = col; box(g, a, top, w, sh, 4); g.fill();
        if (react) {                                                    // реакция — со штриховкой
          g.save(); g.clip(); g.strokeStyle = "rgba(0,0,0,.3)"; g.lineWidth = 3;
          for (x = a - sh; x < a + w; x += 8) { g.beginPath(); g.moveTo(x, top + sh); g.lineTo(x + sh, top); g.stroke(); }
          g.restore();
        }
        if (s[5] > 1.001) { g.strokeStyle = "rgba(255,255,255,.75)"; g.lineWidth = 1.5; box(g, a + 2, top + 2, w - 4, sh - 4, 3); g.stroke(); }
        var c = cams["V" + s[2]], label = !s[2] ? "нет" : "V" + s[2], lx = Math.max(a, 0) + 6;
        var name = !c ? "" : react ? "слушает" : c.wide ? "общий" : "";
        g.save(); box(g, Math.max(a, 0), top, Math.max(0, a + w - Math.max(a, 0) - 3), sh, 4); g.clip();
        g.fillStyle = col === "#FED800" || col === "#8BD450" ? "#1b1700" : "#fff";
        if (a + w - lx > 16) g.fillText(label, lx, top + sh / 2 + (name && a + w - lx > 30 ? -6 : 0.5));
        if (name && a + w - lx > 30) { g.globalAlpha = 0.8; g.font = "10px -apple-system,'Segoe UI',sans-serif"; g.fillText(name, lx, top + sh / 2 + 6); g.font = "600 10.5px -apple-system,'Segoe UI',sans-serif"; }
        g.restore();
      });
      for (i = 0; i < n; i++) {
        var y = ly + i * (lh + 2);
        g.fillStyle = "#1a1a1f"; g.fillRect(0, y, f.w, lh);
        g.fillStyle = PEOPLE[i % PEOPLE.length]; g.globalAlpha = 0.85;
        view.lanes[i].forEach(function (r) { if (r[1] > at && r[0] < at + span) g.fillRect((r[0] - at) * px, y, Math.max(1, (r[1] - r[0]) * px), lh); });
        g.globalAlpha = 1;
      }
      (view.pauses || []).forEach(function (r) { if (r[1] > at && r[0] < at + span) { g.fillStyle = "rgba(255,90,82,.35)"; g.fillRect((r[0] - at) * px, top, (r[1] - r[0]) * px, f.h - top); } });
    }
    function draw() { if (view && big.clientWidth) { drawSmall(); drawBig(); } }
    function move(t) { at = Math.max(0, Math.min(Math.max(0, dur - span), t)); draw(); }
    function x(e, c) { var r = c.getBoundingClientRect(); return (e.clientX - r.left) / r.width; }

    small.addEventListener("mousedown", function (e) { drag = { on: small }; move(x(e, small) * dur - span / 2); });
    big.addEventListener("mousedown", function (e) { drag = { on: big, x: e.clientX, at: at, moved: false }; });
    window.addEventListener("mousemove", function (e) {
      if (!drag) return;
      if (drag.on === small) return move(x(e, small) * dur - span / 2);
      if (Math.abs(e.clientX - drag.x) > 3) drag.moved = true;
      if (drag.moved) move(drag.at - (e.clientX - drag.x) / big.clientWidth * span);
    });
    window.addEventListener("mouseup", function (e) {
      if (drag && drag.on === big && !drag.moved && view && opts.onGo) opts.onGo(at + x(e, big) * span);
      drag = null;
    });
    big.addEventListener("wheel", function (e) {
      if (!view) return;
      e.preventDefault();
      if (e.ctrlKey || e.metaKey || e.altKey) {                          // масштаб
        var p = x(e, big), t = at + p * span;
        span = Math.max(15, Math.min(Math.max(30, dur), span * Math.exp(e.deltaY * 0.004)));
        move(t - p * span);
      } else move(at + (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) / big.clientWidth * span);
    }, { passive: false });
    big.addEventListener("mousemove", function (e) {
      if (!view || !opts.onHover) return;
      var t = at + x(e, big) * span, s = view.shots.filter(function (q) { return t >= q[0] && t < q[1]; })[0];
      opts.onHover(s ? tc(t) + " · " + opts.describe(s) : tc(t));
    });
    big.addEventListener("mouseleave", function () { if (opts.onHover) opts.onHover(""); });
    window.addEventListener("resize", draw);

    return {
      set: function (v, c, d) { var first = !view || dur !== d; view = v; cams = c; dur = d || 1; if (first) {
        span = Math.min(75, dur);
        var s = v.shots.filter(function (q) { return q[2]; })[0];
        at = v.used && v.used.length ? v.used[0][0] : s && s[0] > 5 ? s[0] - 2 : 0;       // не с пустого места, где камеры ещё не включили
      } move(at); },
      look: function (t) { move(t - span * 0.3); }, draw: draw, colors: PEOPLE, wide: WIDE
    };
  }

  window.uBurStrip = { makeStrip: makeStrip, tc: tc, PEOPLE: PEOPLE, WIDE: WIDE };
})();
