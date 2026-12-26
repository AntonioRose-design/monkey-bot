/* Ant Legion Universe — per-universe identity restyle (Antonio, 2026-12-24).
   Each universe is a unique enhanced experience: no same theme color or
   style, super super modern. This module is the ONLY place the MonkeyBot /
   Monkey Emulator identities are applied, so it can land without touching
   the top-page, Remote Relay, or logos work in flight.
     MonkeyBot       photoreal T hero — navy/gold command deck
     Monkey Emulator violet/cyan runtime    — device frames, scanlines, mono
   Neither borrows AccountMaster ice-cyan or Ant META emerald. Presentation
   only: no routine, spend, membership, pet, or shield behavior changes.
   Pet stays off by default; shield protection is never gated. */
(function () {
  "use strict";

  var TOKENS = {
    monkeybot: {
      scope: "universe-monkeybot",
      bg: "#05070a", surface: "#0e1320", surface2: "#121a2c", line: "#26324d",
      accent: "#ffb02e", accentHi: "#ff7a18", brass: "#ffc95c",
      text: "#ffffff", muted: "#a9b2c2", good: "#2ee6a8", bad: "#ff6b7a"
    },
    emulator: {
      scope: "universe-monkey-emulator",
      bg: "#0d0618", surface: "#180d2e", surface2: "#221343", line: "#3b2566",
      accent: "#8b5cf6", accentHi: "#c4b5fd", rim: "#22d3ee",
      text: "#f1eaff", muted: "#b3a3d9", good: "#34d399", bad: "#fb7185"
    }
  };

  function identityFor(pathname, title, search) {
    /* Live MultiPlayer is served at /?view=multiplayer (app/main.py), so the
       pathname alone is "/" — the query is the identity. The title is only a
       fallback: this script runs in <head>, before <title> is parsed when it
       precedes it, so doc.title can still be empty here. */
    var path = String(pathname || "");
    var query = String(search || "");
    var split = path.indexOf("?");
    if (split >= 0) {
      query = path.slice(split) + (query ? "&" + query.replace(/^\?/, "") : "");
      path = path.slice(0, split);
    }
    if (/[?&]view=multiplayer(?:&|$)/i.test(query)) return "emulator";
    var hay = path + " " + String(title || "");
    return /multiplayer|monkey\s*emulator/i.test(hay) ? "emulator" : "monkeybot";
  }

  function monkeyBotCss(t) {
    return [
      /* Remap the page variables: preview navy + solar gold, brown evicted. */
      "html." + t.scope + "{--bg:" + t.bg + ";--panel:" + t.surface + ";--panel2:" + t.surface +
        ";--panel3:" + t.surface2 + ";--line:rgba(255,201,92,.28);--text:" + t.text +
        ";--muted:" + t.muted + ";--dim:#6d7889;--gold:" + t.accent + ";--gold2:#ff7a18" +
        ";--goldwash:rgba(255,176,46,.12);--cyan:" + t.brass + ";--orange:" + t.accentHi +
        ";--red:" + t.bad + ";--shadow:inset 0 1px 0 rgba(255,255,255,.09),inset 0 -2px 0 rgba(0,0,0,.55),0 10px 24px rgba(0,0,0,.4)}",
      "html." + t.scope + " body{background:radial-gradient(ellipse at 45% -20%,rgba(255,176,46,.12),transparent 46%)," + t.bg + "}",
      /* Command deck top bar. */
      "html." + t.scope + " .topbar{background:linear-gradient(180deg,#121a2c,#0a0e16);border-bottom:2px solid " + t.line + ";box-shadow:inset 0 1px 0 rgba(255,255,255,.1),0 6px 18px rgba(0,0,0,.45)}",
      "html." + t.scope + " .brand h1{text-transform:uppercase;font-weight:900;letter-spacing:.03em}",
      "html." + t.scope + " .brandmark{border-color:rgba(255,176,46,.65);background:linear-gradient(145deg,rgba(255,176,46,.28),rgba(180,83,9,.12));color:" + t.accent + ";border-radius:10px;box-shadow:inset 0 1px 0 rgba(255,255,255,.25),0 0 22px rgba(255,176,46,.22)}",
      "html." + t.scope + " .status-dot{background:" + t.accentHi + ";box-shadow:0 0 12px rgba(255,122,24,.85)}",
      /* Glass command plates. */
      "html." + t.scope + " .panel,html." + t.scope + " .routine-card,html." + t.scope + " .fleet-card,html." + t.scope + " .tp-card{background:linear-gradient(170deg," + t.surface2 + "," + t.surface + " 55%);border:1px solid " + t.line + ";border-radius:12px;box-shadow:inset 0 1px 0 rgba(255,255,255,.09),inset 0 -2px 0 rgba(0,0,0,.55),0 10px 24px rgba(0,0,0,.4)}",
      "html." + t.scope + " .panel-head{border-bottom:1px solid rgba(255,201,92,.22)}",
      "html." + t.scope + " .panel-head h2,html." + t.scope + " .tp-head,html." + t.scope + " .upper{text-transform:uppercase;font-weight:900;letter-spacing:.05em}",
      "html." + t.scope + " .upper{color:" + t.accent + "}",
      /* Pressable gold buttons. */
      "html." + t.scope + " button{border-radius:10px;background:" + t.surface2 + ";border-color:" + t.line + ";box-shadow:0 3px 0 rgba(0,0,0,.6),inset 0 1px 0 rgba(255,255,255,.12);text-transform:uppercase;letter-spacing:.02em}",
      "html." + t.scope + " button:hover{border-color:rgba(255,176,46,.65)}",
      "html." + t.scope + " button:active{transform:translateY(2px);box-shadow:0 1px 0 rgba(0,0,0,.6)}",
      "html." + t.scope + " button.primary{background:linear-gradient(180deg," + t.accentHi + "," + t.accent + ");border-color:#ff7a18;color:#1c1000;box-shadow:0 4px 0 #8a4a03}",
      "html." + t.scope + " input,html." + t.scope + " select{background:#0a0e16;border-color:" + t.line + ";border-radius:9px}",
      "html." + t.scope + " input:focus,html." + t.scope + " select:focus{border-color:" + t.accent + ";box-shadow:0 0 0 2px rgba(255,176,46,.25)}",
      "html." + t.scope + " input[type=checkbox]{accent-color:" + t.accent + "}",
      /* Top page / telemetry: KPI numerals, gold bars, honest chips. */
      "html." + t.scope + " .kpi,html." + t.scope + " .tp-kpi{background:#0a0e16;border:1px solid " + t.line + ";border-radius:10px;box-shadow:inset 0 2px 6px rgba(0,0,0,.55)}",
      "html." + t.scope + " .kpi strong,html." + t.scope + " .tp-kpi-n,html." + t.scope + " .tp-big{color:" + t.accent + ";font-weight:900}",
      /* Track is the dark groove; the FILL (i) carries the tone. Painting
         the track amber made every bar look full regardless of %. */
      "html." + t.scope + " .tp-bar{background:#0a0e16;box-shadow:inset 0 1px 4px rgba(0,0,0,.7)}",
      "html." + t.scope + " .tp-bar i{background:" + t.bad + "}",
      "html." + t.scope + " .tp-bar i.tp-mid{background:linear-gradient(90deg,#ff7a18," + t.accentHi + ")}",
      "html." + t.scope + " .tp-bar i.tp-good{background:" + t.good + "}",
      /* Donut is SVG: stroke, not background. */
      "html." + t.scope + " .tp-track{stroke:#121a2c}",
      "html." + t.scope + " .tp-arc-good{stroke:" + t.good + "}html." + t.scope + " .tp-arc-mid{stroke:" + t.accent + "}html." + t.scope + " .tp-arc-low{stroke:" + t.bad + "}html." + t.scope + " .tp-arc-none{stroke:#121a2c}",
      "html." + t.scope + " .tp-routine{border-bottom-color:rgba(255,201,92,.16)}",
      "html." + t.scope + " .tp-kpi.tp-warn{border-color:rgba(255,176,46,.55);background:#1d1607}",
      /* Front-door surfaces the recolor missed: hard-coded cyan/navy in
         the inline sheet survived and washed the identity out. */
      "html." + t.scope + " .runtime-control-strip{background:linear-gradient(180deg,#0e1320,#0a0e16);border-bottom:1px solid " + t.line + "}",
      "html." + t.scope + " .runtime-control-strip .runtime-kicker{color:" + t.muted + "}",
      "html." + t.scope + " .runtime-control-strip .runtime-primary{border-color:rgba(255,176,46,.55);background:linear-gradient(110deg,rgba(255,176,46,.22),rgba(255,122,24,.14));color:" + t.text + "}",
      "html." + t.scope + " .simple-kpi{background:#0a0e16;border-color:" + t.line + "}",
      "html." + t.scope + " #telemetryPanel>summary{color:" + t.text + "}",
      "html." + t.scope + " .status-pill{border-color:" + t.line + ";background:#0a0e16;color:" + t.text + "}",
      "html." + t.scope + " .tp-chip{border:1px solid " + t.line + ";background:" + t.surface2 + ";color:" + t.text + ";text-transform:uppercase;font-weight:850}",
      "html." + t.scope + " .tp-chip-ok{color:" + t.good + "}html." + t.scope + " .tp-chip-warn{color:" + t.accent + "}html." + t.scope + " .tp-chip-fail{color:" + t.bad + "}",
      "html." + t.scope + " .telemetry-panel{border-color:" + t.line + "}",
      /* Relay / self-healing / membership dialogs: glass dialogs. */
      "html." + t.scope + " .glass-dialog-panel,html." + t.scope + " .brain-modal,html." + t.scope + " .membership-modal,html." + t.scope + " .whats-new-dialog{background:linear-gradient(165deg," + t.surface2 + "," + t.surface + ");border:1px solid rgba(255,176,46,.45);border-radius:14px;box-shadow:inset 0 1px 0 rgba(255,255,255,.14),inset 0 -3px 0 rgba(0,0,0,.6),0 32px 90px rgba(0,0,0,.7)}",
      "html." + t.scope + " .glass-dialog-head small{color:" + t.accent + ";text-transform:uppercase;letter-spacing:.14em}",
      "html." + t.scope + " .glass-dialog-actions .glass-primary{background:linear-gradient(180deg," + t.accentHi + "," + t.accent + ");border-color:#ff7a18;color:#1c1000;box-shadow:0 4px 0 #8a4a03}",
      /* Quick Actions: amber engine plate, grouped commands. */
      "html." + t.scope + " .quick-actions-panel{background:radial-gradient(560px 240px at 88% -8%,rgba(245,158,11,.22),transparent 60%),linear-gradient(165deg," + t.surface2 + "," + t.surface + " 58%," + t.bg + ");border:1px solid " + t.accent + ";border-radius:14px;box-shadow:inset 0 1px 0 rgba(251,243,226,.14),0 32px 90px rgba(0,0,0,.7),0 0 30px rgba(245,158,11,.35);color:" + t.text + "}",
      "html." + t.scope + " .quick-actions-header small,html." + t.scope + " .quick-actions-section{color:" + t.accent + "}",
      "html." + t.scope + " .quick-actions-grid button{background:rgba(42,35,23,.72);border:1px solid rgba(245,158,11,.35);border-radius:14px;box-shadow:inset 0 1px 0 rgba(251,243,226,.09),0 3px 0 rgba(0,0,0,.55);color:" + t.text + ";text-transform:none}",
      "html." + t.scope + " .quick-actions-grid button:hover,html." + t.scope + " .quick-actions-grid button.is-active{border-color:" + t.accent + ";background:linear-gradient(90deg,rgba(245,158,11,.22),transparent 80%)}",
      "html." + t.scope + " .qa-icon,html." + t.scope + " .qa-mark{border-color:rgba(245,158,11,.5);color:" + t.accent + "}",
      "html." + t.scope + " .remote-relay-grid{border-color:" + t.line + "}",
      "html." + t.scope + " .tag{background:" + t.surface2 + ";border-color:" + t.line + ";color:" + t.text + "}",
      "html." + t.scope + " .tag.goldtag{color:" + t.accent + ";border-color:rgba(255,176,46,.5)}",
      "html." + t.scope + " :focus-visible{outline:2px solid " + t.accentHi + ";outline-offset:2px}"
    ].join("\n");
  }

  function emulatorCss(t) {
    return [
      /* Violet owns the room; cyan is rim light only (about 85/15). */
      "html." + t.scope + "{--bg:" + t.bg + ";--panel:rgba(24,13,46,.96);--panel2:" + t.surface +
        ";--line:rgba(139,92,246,.34);--violet:" + t.accent + ";--cyan:" + t.rim +
        ";--text:" + t.text + ";--muted:" + t.muted + ";--good:" + t.good + ";--bad:" + t.bad +
        ";--shadow:inset 0 1px 0 rgba(34,211,238,.4),0 18px 44px rgba(0,0,0,.5)}",
      "html." + t.scope + " body{background:radial-gradient(ellipse at 12% -10%,rgba(139,92,246,.3),transparent 40%),radial-gradient(ellipse at 95% 8%,rgba(34,211,238,.1),transparent 32%)," + t.bg + "}",
      "html." + t.scope + " .top{background:rgba(13,6,24,.88);border-bottom:1px solid " + t.line + "}",
      "html." + t.scope + " .mark{border:1px solid rgba(34,211,238,.55);border-radius:14px;background:linear-gradient(145deg,rgba(139,92,246,.45),rgba(34,211,238,.14));box-shadow:inset 0 1px 0 rgba(34,211,238,.6),0 0 30px rgba(139,92,246,.4)}",
      "html." + t.scope + " .brand small,html." + t.scope + " .kicker{font-family:ui-monospace,'SF Mono',Consolas,monospace;color:" + t.accentHi + "}",
      "html." + t.scope + " .kicker:before{content:'> '}",
      /* Device-frame cards: big radii, cyan rim on the top edge. */
      "html." + t.scope + " .hero-main,html." + t.scope + " .hero-side,html." + t.scope + " .panel{background:linear-gradient(160deg," + t.surface2 + "," + t.surface + " 60%);border:1px solid " + t.line + ";border-radius:26px;box-shadow:inset 0 1px 0 rgba(34,211,238,.5),0 18px 44px rgba(0,0,0,.5)}",
      "html." + t.scope + " .hero h2 em{background:linear-gradient(95deg," + t.accentHi + "," + t.accent + ");-webkit-background-clip:text;background-clip:text;color:transparent}",
      "html." + t.scope + " .instance.pro-instance{background:linear-gradient(150deg," + t.surface2 + "," + t.surface + ");border:1px solid " + t.line + ";border-radius:24px;box-shadow:inset 0 1px 0 rgba(34,211,238,.45),0 14px 34px rgba(0,0,0,.45)}",
      /* Instance preview is a little screen: darker glass + scanlines. */
      "html." + t.scope + " .instance-preview{position:relative;border:1px solid rgba(139,92,246,.5);border-radius:16px;background:linear-gradient(160deg,#120826,#0a0418);color:" + t.muted + ";font-family:ui-monospace,'SF Mono',Consolas,monospace;overflow:hidden}",
      "html." + t.scope + " .instance-preview:after{content:'';position:absolute;inset:0;pointer-events:none;background:repeating-linear-gradient(0deg,rgba(196,181,253,.05) 0 1px,transparent 1px 4px)}",
      "html." + t.scope + " .meta,html." + t.scope + " .meter-line,html." + t.scope + " .selection-count{font-family:ui-monospace,'SF Mono',Consolas,monospace}",
      "html." + t.scope + " .state.running{background:" + t.good + ";box-shadow:0 0 14px rgba(52,211,153,.8)}",
      "html." + t.scope + " .meter-track{background:#120826}",
      "html." + t.scope + " .meter-track i{background:linear-gradient(90deg," + t.accent + "," + t.accentHi + ")}",
      "html." + t.scope + " .kpi{background:" + t.surface + ";border:1px solid " + t.line + ";border-radius:18px;box-shadow:inset 0 1px 0 rgba(34,211,238,.35)}",
      "html." + t.scope + " .kpi b{color:" + t.accentHi + "}",
      /* Pill controls, violet primary, cyan only as focus rim. */
      "html." + t.scope + " button{border-radius:999px;background:" + t.surface2 + ";border-color:" + t.line + "}",
      "html." + t.scope + " button:hover{border-color:" + t.accent + "}",
      "html." + t.scope + " button.primary{background:linear-gradient(120deg,#6d28d9," + t.accent + ");border-color:" + t.accent + ";color:#fff;box-shadow:0 8px 26px rgba(139,92,246,.45)}",
      "html." + t.scope + " button.cyan{background:rgba(139,92,246,.16);border-color:rgba(139,92,246,.55);color:" + t.accentHi + "}",
      /* Create Instance (.btn-big, page CSS) must outrank the generic button
         rule above or it loses its violet gradient to surface2. */
      "html." + t.scope + " button.btn-big{background:linear-gradient(135deg,#a78bfa," + t.accent + " 55%,#6d28d9);border-color:transparent;color:#fff;box-shadow:0 10px 28px rgba(139,92,246,.55),inset 0 1px 0 rgba(255,255,255,.35)}",
      "html." + t.scope + " input,html." + t.scope + " select{background:#120826;border-color:" + t.line + ";border-radius:999px}",
      "html." + t.scope + " input:focus,html." + t.scope + " select:focus{border-color:" + t.accent + ";box-shadow:0 0 0 3px rgba(34,211,238,.22)}",
      "html." + t.scope + " .chip{border-color:rgba(139,92,246,.55);color:" + t.accentHi + ";font-family:ui-monospace,'SF Mono',Consolas,monospace}",
      "html." + t.scope + " .runtime-control-strip{background:rgba(13,6,24,.94);border-bottom:1px solid " + t.line + "}",
      "html." + t.scope + " .runtime-control-strip .runtime-primary{background:linear-gradient(120deg,rgba(109,40,217,.55),rgba(139,92,246,.3));border-color:" + t.accent + ";color:#fff}",
      /* Relay / self-healing / quick-actions / setup dialogs: portal frames. */
      "html." + t.scope + " .glass-dialog-panel,html." + t.scope + " .quick-actions-panel,html." + t.scope + " .setup-live-card{background:linear-gradient(160deg," + t.surface2 + "," + t.surface + ");border:1px solid rgba(139,92,246,.6);border-radius:26px;box-shadow:inset 0 1px 0 rgba(34,211,238,.55),0 32px 90px rgba(0,0,0,.7),0 0 44px rgba(139,92,246,.3);color:" + t.text + "}",
      "html." + t.scope + " .glass-dialog-head small,html." + t.scope + " .setup-live-head small{color:" + t.accentHi + ";font-family:ui-monospace,'SF Mono',Consolas,monospace}",
      "html." + t.scope + " .glass-dialog-actions .glass-primary{background:linear-gradient(120deg,#6d28d9," + t.accent + ");border-color:" + t.accent + ";color:#fff}",
      "html." + t.scope + " .quick-actions-header strong{color:" + t.accentHi + "}",
      "html." + t.scope + " .quick-actions-grid button{background:" + t.surface + ";border:1px solid " + t.line + ";border-radius:18px;color:" + t.text + "}",
      "html." + t.scope + " .quick-actions-grid button:hover{border-color:" + t.accent + "}",
      "html." + t.scope + " .quick-actions-header b{color:" + t.text + "}",
      "html." + t.scope + " .quick-actions-header small,html." + t.scope + " .quick-actions-section{color:" + t.accentHi + "}",
      "html." + t.scope + " .quick-actions-grid button.is-active{border-color:" + t.accent + ";background:linear-gradient(90deg,rgba(139,92,246,.28),transparent 80%)}",
      "html." + t.scope + " .qa-icon,html." + t.scope + " .qa-mark{border-color:rgba(139,92,246,.6);color:" + t.accentHi + "}",
      "html." + t.scope + " .setup-live-track{background:#120826}",
      "html." + t.scope + " .setup-live-track i{background:linear-gradient(90deg,#6d28d9," + t.accentHi + ")}",
      "html." + t.scope + " .setup-console{background:#07030f;border-color:" + t.line + ";color:" + t.accentHi + "}",
      "html." + t.scope + " .notice{border-color:rgba(139,92,246,.5);background:rgba(139,92,246,.14);color:" + t.text + "}",
      "html." + t.scope + " :focus-visible{outline:2px solid " + t.rim + ";outline-offset:2px}"
    ].join("\n");
  }

  var REDUCED = "@media (prefers-reduced-motion:reduce){html[class*=universe-] body *,html[class*=universe-] body [class],html[class*=universe-] body *:before,html[class*=universe-] body *:after{animation-duration:.01ms;transition-duration:.01ms}}";

  function cssFor(identity) {
    var t = TOKENS[identity] || TOKENS.monkeybot;
    return (identity === "emulator" ? emulatorCss(t) : monkeyBotCss(t)) + "\n" + REDUCED;
  }

  function apply(doc, location) {
    var loc = location || {};
    var identity = typeof loc === "string"
      ? identityFor(loc, doc && doc.title)
      : identityFor(loc.pathname, doc && doc.title, loc.search);
    var root = doc.documentElement;
    root.classList.add(TOKENS[identity].scope);
    var style = doc.createElement("style");
    style.id = "universe-identity-restyle";
    style.textContent = cssFor(identity);
    (doc.head || root).appendChild(style);
    var meta = doc.querySelector && doc.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", TOKENS[identity].bg);
    return identity;
  }

  if (typeof document !== "undefined" && typeof window !== "undefined") {
    apply(document, window.location);
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { TOKENS: TOKENS, identityFor: identityFor, cssFor: cssFor, apply: apply };
  }
})();
