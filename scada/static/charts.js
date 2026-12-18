/* Minimal canvas line chart: time axis, limit lines, comm-gap shading, hover tooltip.
   No dependencies. */
(function () {
  "use strict";

  function pad2(n) { return String(n).padStart(2, "0"); }
  function clock(ts, withSeconds) {
    const d = new Date(ts * 1000);
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + (withSeconds ? ":" + pad2(d.getSeconds()) : "");
  }
  function dayClock(ts) {
    const d = new Date(ts * 1000);
    return pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " + clock(ts, false);
  }
  function niceStep(span, ticks) {
    const raw = span / ticks, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const n = raw / mag;
    return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * mag;
  }
  const TIME_STEPS = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];

  class LineChart {
    constructor(canvas, opts) {
      this.c = canvas;
      this.o = Object.assign({ color: "#1f5fd6", unit: "", decimals: 1, height: 130, limits: null, gapAfter: 5 }, opts);
      this.points = []; this.gaps = []; this.t0 = 0; this.t1 = 1; this.hover = null;
      canvas.style.height = this.o.height + "px";
      canvas.addEventListener("mousemove", (e) => { this.hover = e.offsetX; this.draw(); });
      canvas.addEventListener("mouseleave", () => { this.hover = null; this.draw(); });
      this._ro = new ResizeObserver(() => this.draw());
      this._ro.observe(canvas);
    }
    destroy() { this._ro.disconnect(); }
    setData(points, gaps, t0, t1) { this.points = points; this.gaps = gaps || []; this.t0 = t0; this.t1 = t1; this.draw(); }
    setLimits(l) { this.o.limits = l; this.draw(); }

    draw() {
      const c = this.c, dpr = window.devicePixelRatio || 1;
      const w = c.clientWidth, h = this.o.height;
      if (!w) return;
      if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
      const g = c.getContext("2d");
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      const L = 52, R = 10, T = 8, B = 20, pw = w - L - R, ph = h - T - B;
      const pts = this.points, lim = this.o.limits || {};
      let lo = Infinity, hi = -Infinity;
      for (const p of pts) { lo = Math.min(lo, p[2] != null ? p[2] : p[1]); hi = Math.max(hi, p[3] != null ? p[3] : p[1]); }
      for (const k of ["low", "high"]) if (lim[k] != null) { lo = Math.min(lo, lim[k]); hi = Math.max(hi, lim[k]); }
      if (!isFinite(lo)) { lo = 0; hi = 1; }
      if (hi - lo < 1e-6) { lo -= 1; hi += 1; }
      const padY = (hi - lo) * 0.08; lo -= padY; hi += padY;
      const X = (t) => L + ((t - this.t0) / (this.t1 - this.t0)) * pw;
      const Y = (v) => T + (1 - (v - lo) / (hi - lo)) * ph;

      g.font = "11px 'Segoe UI', system-ui, sans-serif";
      g.textBaseline = "middle"; g.lineWidth = 1;
      // y grid
      const ys = niceStep(hi - lo, 4);
      g.textAlign = "right";
      for (let v = Math.ceil(lo / ys) * ys; v <= hi; v += ys) {
        const y = Math.round(Y(v)) + 0.5;
        g.strokeStyle = "#eef1f5"; g.beginPath(); g.moveTo(L, y); g.lineTo(L + pw, y); g.stroke();
        g.fillStyle = "#7a8896"; g.fillText(v.toFixed(Math.max(0, this.o.decimals - (ys >= 1 ? 1 : 0))), L - 7, y);
      }
      // x grid
      const span = this.t1 - this.t0;
      const step = TIME_STEPS.find((s) => span / s <= 8) || 86400;
      g.textAlign = "center"; g.textBaseline = "top";
      for (let t = Math.ceil(this.t0 / step) * step; t <= this.t1; t += step) {
        const x = Math.round(X(t)) + 0.5;
        g.strokeStyle = "#f1f3f6"; g.beginPath(); g.moveTo(x, T); g.lineTo(x, T + ph); g.stroke();
        g.fillStyle = "#7a8896";
        g.fillText(span > 2 * 86400 ? dayClock(t) : clock(t, step < 60), x, T + ph + 5);
      }
      // comm gaps
      for (const [a, b] of this.gaps) {
        const x0 = Math.max(L, X(a)), x1 = Math.min(L + pw, X(b == null ? this.t1 : b));
        if (x1 <= x0) continue;
        g.fillStyle = "rgba(43,52,64,.10)"; g.fillRect(x0, T, x1 - x0, ph);
        g.fillStyle = "rgba(43,52,64,.55)"; g.textAlign = "left"; g.textBaseline = "top";
        if (x1 - x0 > 60) g.fillText("comm lost", x0 + 5, T + 4);
      }
      // limit lines
      g.setLineDash([5, 4]); g.lineWidth = 1.2; g.textAlign = "left"; g.textBaseline = "bottom";
      for (const k of ["low", "high"]) {
        if (lim[k] == null) continue;
        const y = Math.round(Y(lim[k])) + 0.5;
        g.strokeStyle = "rgba(198,40,40,.65)"; g.beginPath(); g.moveTo(L, y); g.lineTo(L + pw, y); g.stroke();
        g.fillStyle = "rgba(198,40,40,.85)"; g.fillText(k === "high" ? "HIGH" : "LOW", L + 4, k === "high" ? y - 2 : y - 2);
      }
      g.setLineDash([]);
      // series (break the line at holes / known gaps)
      const maxDt = this.o.gapAfter * Math.max(1, this.points.length > 1 ? medianDt(pts) : 1);
      const inGap = (t) => this.gaps.some(([a, b]) => t >= a && t <= (b == null ? Infinity : b));
      g.strokeStyle = this.o.color; g.lineWidth = 1.7; g.lineJoin = "round";
      g.beginPath();
      let prev = null;
      for (const p of pts) {
        const x = X(p[0]), y = Y(p[1]);
        if (prev === null || p[0] - prev > maxDt || inGap(p[0])) g.moveTo(x, y); else g.lineTo(x, y);
        prev = p[0];
      }
      g.stroke();
      // hover
      if (this.hover != null && pts.length) {
        const tx = this.t0 + ((this.hover - L) / pw) * (this.t1 - this.t0);
        let best = pts[0];
        for (const p of pts) if (Math.abs(p[0] - tx) < Math.abs(best[0] - tx)) best = p;
        const hx = X(best[0]), hy = Y(best[1]);
        if (hx >= L && hx <= L + pw) {
          g.strokeStyle = "rgba(28,39,51,.35)"; g.lineWidth = 1;
          g.beginPath(); g.moveTo(Math.round(hx) + .5, T); g.lineTo(Math.round(hx) + .5, T + ph); g.stroke();
          g.fillStyle = this.o.color; g.beginPath(); g.arc(hx, hy, 3.5, 0, 6.3); g.fill();
          const txt = best[1].toFixed(this.o.decimals) + " " + this.o.unit + "   " + (span > 86400 ? dayClock(best[0]) : clock(best[0], true));
          g.font = "600 12px 'Segoe UI', system-ui, sans-serif";
          const tw = g.measureText(txt).width + 14;
          const bx = Math.min(Math.max(hx - tw / 2, L), L + pw - tw), by = T + 2;
          g.fillStyle = "rgba(28,39,51,.92)"; roundRect(g, bx, by, tw, 22, 5); g.fill();
          g.fillStyle = "#fff"; g.textAlign = "left"; g.textBaseline = "middle"; g.fillText(txt, bx + 7, by + 11.5);
        }
      }
    }
  }
  function medianDt(pts) {
    const d = [];
    for (let i = 1; i < Math.min(pts.length, 60); i++) d.push(pts[i][0] - pts[i - 1][0]);
    d.sort((a, b) => a - b);
    return d[Math.floor(d.length / 2)] || 1;
  }
  function roundRect(g, x, y, w, h, r) {
    g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r);
    g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath();
  }
  window.LineChart = LineChart;
})();
