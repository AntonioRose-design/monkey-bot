/* Ant Legion Universe — per-universe identity restyle (Antonio, 2026-12-24).
   Each universe is a unique enhanced experience: no same theme color or
   style, super super modern. This module is the ONLY place the MonkeyBot /
   Monkey Emulator identities are applied, so it can land without touching
   the top-page, Remote Relay, or logos work in flight.
     MonkeyBot       amber/gold fleet engine — riveted plates, industrial type
     Monkey Emulator violet/cyan runtime    — device frames, scanlines, mono
   Neither borrows AccountMaster ice-cyan or Ant META emerald. Presentation
   only: no routine, spend, membership, pet, or shield behavior changes.
   Pet stays off by default; shield protection is never gated. */
(function () {
  "use strict";

  var TOKENS = {
    monkeybot: {
      /* Approved top-page preview palette exactly (Antonio 2026-12-24:
         "still not doing it the way that preview build was" -- the brown
         mono deck was rejected live). Figma primary/accent kept:
         #F59E0B / #FBBF24; Figma bg/surface brown tokens are superseded
         by the preview and must be updated in Figma to match. */
      scope: "universe-monkeybot",
      bg: "#07090f", surface: "#0e1320", surface2: "#121a2c", line: "#26324d",
      accent: "#f59e0b", accentHi: "#fbbf24", brass: "#f5c542",
      text: "#eef2ff", muted: "#94a3c4", good: "#2ee6a8", bad: "#ff6b7a"
    },
    emulator: {
      scope: "universe-monkey-emulator",
      bg: "#0d0618", surface: "#1b0f33", surface2: "#221343", line: "#4c1d95",
      accent: "#8b5cf6", accentHi: "#c4b5fd", rim: "#22d3ee",
      text: "#f1efff", muted: "#a99bc7", good: "#34d399", bad: "#fb7185"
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
      /* Remap the page variables: warm charcoal + engine amber, cyan evicted. */
      "html." + t.scope + "{--bg:" + t.bg + ";--panel:" + t.surface + ";--panel2:" + t.surface +
        ";--panel3:" + t.surface2 + ";--line:rgba(245,197,66,.28);--text:" + t.text +
        ";--muted:" + t.muted + ";--dim:#667286;--gold:" + t.accent + ";--gold2:#d4a72c" +
        ";--goldwash:rgba(245,158,11,.12);--cyan:" + t.brass + ";--orange:" + t.accentHi +
        ";--red:" + t.bad + ";--shadow:inset 0 1px 0 rgba(238,242,255,.09),inset 0 -2px 0 rgba(0,0,0,.55),0 10px 24px rgba(0,0,0,.4)}",
      "html." + t.scope + " body{background:radial-gradient(ellipse at 45% -20%,rgba(245,158,11,.12),transparent 46%)," + t.bg + "}",
      /* Machine fascia top bar with rivet row. */
      "html." + t.scope + " .topbar{background:linear-gradient(180deg,#121a2c,#0b101d);border-bottom:2px solid " + t.line + ";box-shadow:inset 0 1px 0 rgba(238,242,255,.1),0 6px 18px rgba(0,0,0,.45)}",
      "html." + t.scope + " .brand h1{font-weight:900;letter-spacing:.01em}",
      "html." + t.scope + " .brandmark{border-color:rgba(245,158,11,.65);background:linear-gradient(145deg,rgba(245,158,11,.28),rgba(180,83,9,.12));color:" + t.accent + ";border-radius:10px;box-shadow:inset 0 1px 0 rgba(238,242,255,.25),0 0 22px rgba(245,158,11,.22)}",
      "html." + t.scope + " .status-dot{background:" + t.accentHi + ";box-shadow:0 0 12px rgba(251,191,36,.85)}",
      /* Riveted plates, not glass. */
      "html." + t.scope + " .panel,html." + t.scope + " .routine-card,html." + t.scope + " .fleet-card,html." + t.scope + " .tp-card{background:linear-gradient(170deg," + t.surface2 + "," + t.surface + " 55%);border:1px solid " + t.line + ";border-radius:16px;box-shadow:0 18px 40px rgba(0,0,0,.5)}",
      "html." + t.scope + " .panel-head{border-bottom:1px solid rgba(245,197,66,.22)}",
      "html." + t.scope + " .panel-head h2,html." + t.scope + " .tp-head,html." + t.scope + " .upper{text-transform:uppercase;font-weight:900;letter-spacing:.05em}",
      "html." + t.scope + " .upper{color:" + t.brass + "}",
      /* Chunky pressable buttons with a hard bottom edge. */
      "html." + t.scope + " button{border-radius:10px;background:" + t.surface2 + ";border-color:" + t.line + ";box-shadow:0 3px 0 rgba(0,0,0,.6),inset 0 1px 0 rgba(238,242,255,.12);letter-spacing:.01em}",
      "html." + t.scope + " button:hover{border-color:rgba(245,158,11,.65)}",
      "html." + t.scope + " button:active{transform:translateY(2px);box-shadow:0 1px 0 rgba(0,0,0,.6)}",
      "html." + t.scope + " button.primary{background:linear-gradient(180deg," + t.accentHi + "," + t.accent + ");border-color:#6b5518;color:#241300;box-shadow:0 4px 0 #171207}",
      "html." + t.scope + " input,html." + t.scope + " select{background:#0a0e15;border-color:" + t.line + ";border-radius:9px}",
      "html." + t.scope + " input:focus,html." + t.scope + " select:focus{border-color:" + t.accent + ";box-shadow:0 0 0 2px rgba(245,158,11,.25)}",
      "html." + t.scope + " input[type=checkbox]{accent-color:" + t.accent + "}",
      /* Top page / telemetry: gauge numerals, piston bars, honest chips. */
      "html." + t.scope + " .kpi,html." + t.scope + " .tp-kpi{background:#0a0e15;border:1px solid " + t.line + ";border-radius:10px;box-shadow:inset 0 2px 6px rgba(0,0,0,.55)}",
      "html." + t.scope + " .kpi strong,html." + t.scope + " .tp-kpi-n,html." + t.scope + " .tp-big{color:" + t.accent + ";font-weight:900}",
      /* Track is the dark groove; the FILL (i) carries the tone. Painting
         the track amber made every bar look full regardless of %. */
      "html." + t.scope + " .tp-bar{background:#0a0e15;box-shadow:inset 0 1px 4px rgba(0,0,0,.7)}",
      "html." + t.scope + " .tp-bar i{background:" + t.bad + "}",
      "html." + t.scope + " .tp-bar i.tp-mid{background:linear-gradient(90deg,#ffb020," + t.accentHi + ")}",
      "html." + t.scope + " .tp-bar i.tp-good{background:" + t.good + "}",
      /* Donut is SVG: stroke, not background. */
      "html." + t.scope + " .tp-track{stroke:#121a2c}",
      "html." + t.scope + " .tp-arc-good{stroke:" + t.good + "}html." + t.scope + " .tp-arc-mid{stroke:" + t.accent + "}html." + t.scope + " .tp-arc-low{stroke:" + t.bad + "}html." + t.scope + " .tp-arc-none{stroke:#121a2c}",
      "html." + t.scope + " .tp-routine{border-bottom-color:rgba(245,197,66,.16)}",
      "html." + t.scope + " .tp-kpi.tp-warn{border-color:rgba(245,158,11,.55);background:#1d1607}",
      /* Front-door surfaces the recolor missed: hard-coded cyan/navy in
         the inline sheet survived and washed the identity out. */
      "html." + t.scope + " .runtime-control-strip{background:linear-gradient(180deg,#101a30,#0a0e15);border-bottom:1px solid " + t.line + "}",
      "html." + t.scope + " .runtime-control-strip .runtime-kicker{color:" + t.muted + "}",
      "html." + t.scope + " .runtime-control-strip .runtime-primary{border-color:rgba(245,158,11,.55);background:linear-gradient(110deg,rgba(245,158,11,.22),rgba(251,191,36,.14));color:" + t.text + "}",
      "html." + t.scope + " .simple-kpi{background:#0a0e15;border-color:" + t.line + "}",
      "html." + t.scope + " #telemetryPanel>summary{color:" + t.text + "}",
      "html." + t.scope + " .status-pill{border-color:" + t.line + ";background:#0a0e15;color:" + t.text + "}",
      "html." + t.scope + " .tp-chip{border:1px solid " + t.line + ";background:" + t.surface2 + ";color:" + t.text + ";text-transform:uppercase;font-weight:850}",
      "html." + t.scope + " .tp-chip-ok{color:" + t.good + "}html." + t.scope + " .tp-chip-warn{color:" + t.accent + "}html." + t.scope + " .tp-chip-fail{color:" + t.bad + "}",
      "html." + t.scope + " .telemetry-panel{border-color:" + t.line + "}",
      /* Relay / self-healing / membership dialogs: riveted plate dialogs. */
      "html." + t.scope + " .glass-dialog-panel,html." + t.scope + " .brain-modal,html." + t.scope + " .membership-modal,html." + t.scope + " .whats-new-dialog{background:linear-gradient(165deg," + t.surface2 + "," + t.surface + ");border:1px solid rgba(245,158,11,.45);border-radius:14px;box-shadow:inset 0 1px 0 rgba(238,242,255,.14),inset 0 -3px 0 rgba(0,0,0,.6),0 32px 90px rgba(0,0,0,.7)}",
      "html." + t.scope + " .glass-dialog-head small{color:" + t.accent + ";text-transform:uppercase;letter-spacing:.14em}",
      "html." + t.scope + " .glass-dialog-actions .glass-primary{background:linear-gradient(180deg," + t.accentHi + "," + t.accent + ");border-color:#6b5518;color:#241300;box-shadow:0 4px 0 #171207}",
      "html." + t.scope + " .remote-relay-grid{border-color:" + t.line + "}",
      "html." + t.scope + " .tag{background:" + t.surface2 + ";border-color:" + t.line + ";color:" + t.text + "}",
      "html." + t.scope + " .tag.goldtag{color:" + t.accent + ";border-color:rgba(245,158,11,.5)}",
      /* Simple Mode: preview plates, not plain brown boxes. */
      "html." + t.scope + " #simpleModePanel{background:radial-gradient(900px 420px at 80% -10%,#1b2a4d 0,transparent 60%),linear-gradient(180deg," + t.surface2 + "," + t.surface + ");border:1px solid " + t.line + ";border-radius:18px}",
      "html." + t.scope + " .simple-hero h2{font-size:28px;font-weight:900}",
      "html." + t.scope + " .simple-kpi,html." + t.scope + " .onboard-step{background:" + t.surface + ";border:1px solid " + t.line + ";border-radius:14px;padding:14px;box-shadow:0 18px 40px rgba(0,0,0,.45)}",
      "html." + t.scope + " .simple-kpi strong{font-size:26px;font-weight:900;color:" + t.text + "}",
      "html." + t.scope + " .simple-kpi small,html." + t.scope + " .onboard-step p{color:" + t.muted + "}",
      "html." + t.scope + " .onboard-step.done{border-color:rgba(46,230,168,.55)}",
      "html." + t.scope + " .onboard-step.done .step-state{color:" + t.good + "}",
      "html." + t.scope + " .simple-presets button{border-radius:999px;min-height:44px}",
      "html." + t.scope + " .simple-actions .big{min-height:48px;border-radius:12px}",
      /* Top page cards keep preview navy/gold/green exactly. */
      "html." + t.scope + " .tp-card{background:linear-gradient(180deg,#121a2c,#0e1320);border:1px solid #26324d;border-radius:18px;padding:18px}",
      "html." + t.scope + " .tp-kpi{background:#0e1320;border:1px solid #26324d;border-radius:14px;padding:14px}",
      "html." + t.scope + " .tp-kpi-n{font-size:26px;color:" + t.text + "}",
      "html." + t.scope + " .tp-bar{background:#1c2740}",
      "html." + t.scope + " .tp-track{stroke:#24304d}",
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
      "html." + t.scope + " .setup-live-track{background:#120826}",
      "html." + t.scope + " .setup-live-track i{background:linear-gradient(90deg,#6d28d9," + t.accentHi + ")}",
      "html." + t.scope + " .setup-console{background:#07030f;border-color:" + t.line + ";color:" + t.accentHi + "}",
      "html." + t.scope + " .notice{border-color:rgba(139,92,246,.5);background:rgba(139,92,246,.14);color:" + t.text + "}",
      "html." + t.scope + " :focus-visible{outline:2px solid " + t.rim + ";outline-offset:2px}"
    ].join("\n");
  }

  var REDUCED = "@media (prefers-reduced-motion:reduce){html[class*=universe-] *,html[class*=universe-] *:before,html[class*=universe-] *:after{animation-duration:.01ms!important;transition-duration:.01ms!important}}";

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
