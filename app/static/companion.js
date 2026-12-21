/* Universe Companion — animated pet with live expressions for MonkeyBot.
   DEFAULT OFF: the pet overlapped the Visual Routine Recorder /
   confidence panel and clipped at the right edge, so it now renders
   only after explicit opt-in via a [data-companion-toggle] button
   (top bar / Quick actions) or Customize. When off, the root element
   is not in the DOM at all — no pet, pill, bubble, or polling.
   Zero-dependency. Characters are hand-built vector SVG (gradients, rim
   light, detailed faces); expression state machine is wired to real bot
   state via /api/fleet/status + /api/telemetry/runs with idle fallback.
   See docs/PET_COMPANION.md. */
(() => {
'use strict';

/* ---------- pure state mapping (unit-tested) ---------- */
const STATES = ['idle', 'working', 'success', 'concerned', 'surprised', 'sleeping', 'alert'];
const LEGACY = { happy: 'success', sleepy: 'sleeping', scanning: 'working', failed: 'concerned' };
const routineLabel = (key) => String(key || 'Routine').replace(/_/g, ' ')
  .replace(/\b\w/g, (c) => c.toUpperCase());
const ageMs = (iso, now) => {
  const t = Date.parse(iso || '');
  return Number.isFinite(t) ? now - t : Infinity;
};

/* Map real bot status to an expression + speech line.
   input: { fleet: {instances:[...], counts:{...}} | null,
            runs:  [telemetry run, newest first] | null,
            now:   epoch ms }
   Priority: alert > working > success/surprised/concerned (recent) >
             sleeping (nothing running) > idle. */
function mapStatusToExpression(input) {
  const now = (input && input.now) || Date.now();
  const fleet = (input && input.fleet) || null;
  const runs = Array.isArray(input && input.runs) ? input.runs : [];
  const instances = fleet && Array.isArray(fleet.instances) ? fleet.instances : [];
  const latest = runs[0] || null;

  const threat = instances.find((i) => i && i.health === 'Attention' &&
    /threat|attack|freeze/i.test(String(i.health_reason || '')));
  if (threat) return { state: 'alert', line: 'Incoming threat or freeze detected — check the nest!' };

  const runningRun = runs.find((r) => r && r.outcome === 'running');
  const runningInst = instances.find((i) => i && (i.status === 'Running' ||
    i.task_status === 'running' || i.task_status === 'claimed'));
  if (runningRun || runningInst) {
    const key = (runningRun && runningRun.routine_key) ||
      String((runningInst && runningInst.current_task) || '').split('•')[0].trim();
    return { state: 'working', line: key ? `${routineLabel(key)}…` : 'Working…' };
  }

  if (latest && ageMs(latest.finished_at || latest.started_at, now) < 120000) {
    const label = routineLabel(latest.routine_key);
    if (latest.outcome === 'success' && Number(latest.dismissal_count) > 0)
      return { state: 'surprised', line: `Popup dismissed — ${label} complete ✓` };
    if (latest.outcome === 'success')
      return { state: 'success', line: `${label} complete ✓` };
    if (latest.failure_code === 'popup_blocked' || Number(latest.popup_count) > 0)
      return { state: 'surprised', line: 'Popup in the way — parked, will retry.' };
    if (['transient_failure', 'timeout'].includes(latest.outcome))
      return { state: 'concerned', line: `${label} hit a snag — retrying with backoff.` };
    if (['safety_block', 'permanent_failure'].includes(latest.outcome))
      return { state: 'concerned', line: `${label} blocked safely. Nothing was spent.` };
  }

  const anyOnline = instances.some((i) => i && (i.emulator_status === 'online' || i.bot_enabled));
  if (fleet && instances.length && !anyOnline)
    return { state: 'sleeping', line: 'All nests asleep. Wake me when the fleet starts.' };
  if (!fleet && !runs.length)
    return { state: 'idle', line: '' };
  return { state: 'idle', line: '' };
}

/* ---------- placement / interaction math (unit-tested) ---------- */
const SIZES = { small: 80, medium: 128, large: 168 };
const PET_ASPECT = 1.25;               /* height = width * 1.25 (120x150 art) */
const EDGE_MARGIN = 36;                /* safe gap from viewport edges:
   covers the halo overflow (10% of size), tuck button (-7px), and the
   desktop webview scrollbar, which innerWidth includes — at 18px the
   pet sat half-clipped against the right edge of the desktop window */
const SNAP_PX = 26;                    /* drag-end snap-to-edge distance */
const DRAG_THRESHOLD_PX = 6;           /* below this a press is a click */
const LEGACY_DEFAULT_POS = { x: 22, y: 25 };  /* pre-v2 top-left default */
const clampNum = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function clampPosition(x, y, viewW, viewH, size, margin = EDGE_MARGIN) {
  const maxX = Math.max(0, viewW - size - margin);
  const maxY = Math.max(0, viewH - size * PET_ASPECT - margin);
  return {
    x: clampNum(Number(x) || 0, Math.min(margin, maxX), maxX),
    y: clampNum(Number(y) || 0, Math.min(margin, maxY), maxY),
  };
}
/* Home corner: bottom-right, clear of the deck/panels and Start/Pause. */
function defaultPosition(viewW, viewH, size) {
  return clampPosition(viewW - size - EDGE_MARGIN,
    viewH - size * PET_ASPECT - EDGE_MARGIN, viewW, viewH, size);
}
function snapPosition(x, y, viewW, viewH, size) {
  const p = clampPosition(x, y, viewW, viewH, size);
  const maxX = Math.max(0, viewW - size - EDGE_MARGIN);
  const maxY = Math.max(0, viewH - size * PET_ASPECT - EDGE_MARGIN);
  if (p.x - EDGE_MARGIN <= SNAP_PX) p.x = Math.min(EDGE_MARGIN, maxX);
  if (maxX - p.x <= SNAP_PX) p.x = maxX;
  if (p.y - EDGE_MARGIN <= SNAP_PX) p.y = Math.min(EDGE_MARGIN, maxY);
  if (maxY - p.y <= SNAP_PX) p.y = maxY;
  return p;
}
/* Unmoved pets stay anchored to the home corner (also across resizes);
   moved pets keep their spot, clamped into the current viewport. */
function resolvePosition(saved, viewW, viewH, size) {
  if (saved && saved.moved && Number.isFinite(saved.x) && Number.isFinite(saved.y))
    return { ...clampPosition(saved.x, saved.y, viewW, viewH, size), moved: true };
  return { ...defaultPosition(viewW, viewH, size), moved: false };
}
/* Migration: v1 auto-saved x/y on any settings change, so a saved spot
   equal to the old default means "never dragged" -> adopt the new home
   corner. Any other saved spot could only come from dragging -> keep it.
   (Someone who dragged exactly onto 22,25 gets the new corner; the Reset
   button / R key / drag puts them anywhere they like.) */
function migrateSettings(saved) {
  const s = { ...(saved || {}) };
  const hasPos = Number.isFinite(s.x) && Number.isFinite(s.y);
  if (s.moved === undefined) {
    s.moved = hasPos &&
      !(s.x === LEGACY_DEFAULT_POS.x && s.y === LEGACY_DEFAULT_POS.y);
  }
  if (!s.moved) { s.x = null; s.y = null; }
  if (!SIZES[s.scale]) s.scale = 'medium';
  /* Default OFF, including for existing installs: legacy settings have
     no `enabled` field, and only an explicit post-change opt-in
     (enabled === true, written by the toggle) turns the pet on. */
  s.enabled = s.enabled === true;
  return s;
}
const isDrag = (dx, dy, threshold = DRAG_THRESHOLD_PX) =>
  Math.hypot(dx, dy) > threshold;
/* Sparse idle life: one gentle action every ~9-23s, mostly looking around. */
const idleDelay = (r) => 9000 + clampNum(Number(r) || 0, 0, 1) * 14000;
function pickIdleAction(r) {
  const v = clampNum(Number(r) || 0, 0, 0.999999);
  if (v < 0.38) return 'look';
  if (v < 0.58) return 'stretch';
  if (v < 0.72) return 'yawn';
  if (v < 0.88) return 'wave';
  return 'chatter';
}
/* Rapid pokes escalate: hello -> happy -> excited -> dizzy. */
const pokeTier = (n) => (n >= 4 ? 'dizzy' : n === 3 ? 'excited'
  : n === 2 ? 'happy' : 'hello');

/* Face rig anchors per skin (viewBox 0 0 120 150). */
/* Face rig anchors per skin (viewBox 0 0 120 150). */
const FACE = {
  'cyber-primate':    { eyes: [[46, 52], [74, 52]], mouth: [60, 72], browY: 40 },
  'royal-ant':        { eyes: [[46, 58], [74, 58]], mouth: [60, 76], browY: 46 },
  'ghost-bot':        { eyes: [[47, 58], [73, 58]], mouth: [60, 76], browY: 46 },
  'cloud-terminal':   { eyes: [[47, 62], [73, 62]], mouth: [60, 82], browY: 50 },
  'shellback-tortoise': { eyes: [[47, 46], [73, 46]], mouth: [60, 62], browY: 35 },
};
/* Every mouth shape uses the SAME path structure (M Q Q Z, 10 numbers)
   so JS can morph between expressions instead of hard-swapping. */
function mouthPath(skin, st) {
  const [x, y] = (FACE[skin] || FACE['cyber-primate']).mouth;
  const shape = {            /* [halfWidth, lowerCurve, upperCurve, yOffset] */
    idle: [6, 7, 2, 0], success: [8, 13, 3, -2], working: [5, 1, 0, 1],
    concerned: [6, -6, -2, 4], surprised: [3.5, 9, -5, 0],
    alert: [6, -4, -1, 3], sleeping: [4, 4, 1, 1], yawn: [4.5, 12, -6, 1],
  }[st] || [6, 7, 2, 0];
  const [w, lo, hi, dy] = shape;
  return `M${x - w} ${y + dy}Q${x} ${y + dy + lo} ${x + w} ${y + dy}` +
    `Q${x} ${y + dy + hi} ${x - w} ${y + dy}Z`;
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { mapStatusToExpression, STATES, LEGACY, routineLabel,
    SIZES, EDGE_MARGIN, DRAG_THRESHOLD_PX, clampPosition, defaultPosition,
    snapPosition, resolvePosition, migrateSettings, isDrag, idleDelay,
    pickIdleAction, pokeTier, mouthPath };
}
if (typeof document === 'undefined') return;

/* ---------- settings ---------- */
const KEY = 'universe-companion-v1';
const SKINS = ['cyber-primate', 'royal-ant', 'ghost-bot', 'cloud-terminal', 'shellback-tortoise'];
const NAMES = {
  'cyber-primate': 'MonkeyBot Cyber-Primate',
  'royal-ant': 'Colossus Royal Ant',
  'ghost-bot': 'Ghost Emulator Bot',
  'cloud-terminal': 'Cloud Terminal Buddy',
  'shellback-tortoise': 'Colossus Shellback Tortoise',
};
const SHORT = {
  'cyber-primate': 'Cyber-Primate', 'royal-ant': 'Royal Ant',
  'ghost-bot': 'Ghost Emulator Bot', 'cloud-terminal': 'Cloud Terminal Buddy',
  'shellback-tortoise': 'Shellback Tortoise',
};
const ACCENTS = {
  'cyber-primate': '#f5c542', 'royal-ant': '#42d392', 'ghost-bot': '#42f5ff',
  'cloud-terminal': '#a6e9f3', 'shellback-tortoise': '#d9b65d',
};
const IDLE_CHATTER = {
  'cyber-primate': ['Nests locked and loaded — say the word, Boss.', 'Watching every screen so you don\'t have to.'],
  'royal-ant': ['For the Swarm! March queues reporting ready.', 'Queen chamber defenses nominal.'],
  'ghost-bot': ['Running silent. Framebuffer locked and watching.', 'Zero lag detected.'],
  'cloud-terminal': ['>_ status: all green.', 'Logs clean. Coffee\'s on you.'],
  'shellback-tortoise': ['Slow is smooth, smooth is fast.', 'Steady pace wins every SvS.'],
};
const defaults = () => ({ skin: SKINS[0], accent: ACCENTS[SKINS[0]], scale: 'medium',
  x: null, y: null, moved: false, tucked: false, chatter: true, enabled: false });
const read = () => {
  try {
    return Object.assign(defaults(),
      migrateSettings(JSON.parse(localStorage.getItem(KEY) || '{}')));
  } catch { return defaults(); }
};
let settings = read();
if (!SKINS.includes(settings.skin)) settings.skin = SKINS[0];
let state = 'sleeping';
let drag = null;
let previewUntil = 0;
let lastLine = '';

/* ---------- character art ----------
   viewBox 0 0 120 150. Every skin shares the face rig:
   .uc-eye (with .uc-pupil), .uc-brow, .uc-mouth, .uc-cheek,
   plus state accessories .uc-fx-* shown by data-state CSS.
   Mouth anchor differs per skin; JS swaps mouth path per state. */
const eye = (cx, cy, iris) => `
  <g class="uc-eye" transform="translate(${cx} ${cy})">
    <ellipse rx="8.5" ry="9.5" fill="#fff"/>
    <g class="uc-pupil">
      <circle r="5.2" fill="${iris}"/>
      <circle r="2.6" fill="#10131c"/>
      <circle cx="-1.8" cy="-2" r="1.7" fill="#fff"/>
      <circle cx="2" cy="2.4" r=".9" fill="#fff" opacity=".8"/>
    </g>
    <path class="uc-lid" d="M-8.5 0a8.5 9.5 0 0 1 17 0Z" fill="rgba(10,12,20,.92)" opacity="0"/>
  </g>`;
const brows = (f, color) => `
  <path class="uc-brow uc-brow-l" d="M${f.eyes[0][0] - 8} ${f.browY}q8-4 16-1" fill="none" stroke="${color}" stroke-width="3.4" stroke-linecap="round"/>
  <path class="uc-brow uc-brow-r" d="M${f.eyes[1][0] - 8} ${f.browY - 1}q8-3 16 1" fill="none" stroke="${color}" stroke-width="3.4" stroke-linecap="round"/>`;
const cheeks = (f) => `
  <ellipse class="uc-cheek" cx="${f.eyes[0][0] - 13}" cy="${f.mouth[1] - 4}" rx="6" ry="3.6" fill="#ff9d9d" opacity="0"/>
  <ellipse class="uc-cheek" cx="${f.eyes[1][0] + 13}" cy="${f.mouth[1] - 4}" rx="6" ry="3.6" fill="#ff9d9d" opacity="0"/>`;
const mouth = (f) => `<path class="uc-mouth" d="${mouthPath(
  Object.keys(FACE).find((k) => FACE[k] === f) || 'cyber-primate', 'idle')}"
  fill="none" stroke="#2a1a12" stroke-width="3" stroke-linecap="round"
  stroke-linejoin="round"/>`;
const fx = (f) => `
  <g class="uc-fx uc-fx-sparkles" fill="var(--uc-accent)">
    <path d="M18 34l2.2 5.8L26 42l-5.8 2.2L18 50l-2.2-5.8L10 42l5.8-2.2Z"/>
    <path d="M102 26l1.8 4.7 4.7 1.8-4.7 1.8L102 39l-1.8-4.7-4.7-1.8 4.7-1.8Z"/>
    <circle cx="96" cy="58" r="2.6"/><circle cx="24" cy="66" r="2.2"/>
  </g>
  <path class="uc-fx uc-fx-sweat" d="M${f.eyes[1][0] + 16} ${f.browY - 2}q5 8 0 12q-5-4 0-12Z" fill="#7dd3fc"/>
  <g class="uc-fx uc-fx-zzz" fill="var(--uc-accent)" font-weight="900" font-family="system-ui">
    <text class="uc-z1" x="88" y="30" font-size="13">z</text>
    <text class="uc-z2" x="98" y="18" font-size="17">Z</text>
  </g>
  <g class="uc-fx uc-fx-alert" font-family="system-ui" font-weight="900">
    <circle cx="98" cy="24" r="11" fill="#fb7185"/>
    <text x="98" y="30" font-size="16" fill="#fff" text-anchor="middle">!</text>
  </g>
  <circle class="uc-fx uc-fx-ring" cx="60" cy="72" r="56" fill="none"
    stroke="var(--uc-accent)" stroke-width="2.5" stroke-dasharray="14 338" stroke-linecap="round" opacity=".85"/>`;

function characterSVG(skin) {
  const f = FACE[skin] || FACE['cyber-primate'];
  const uid = skin.replace(/[^a-z]/g, '');
  const defs = `<defs>
    <linearGradient id="ucg-body-${uid}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" class="uc-stop-hi"/><stop offset="1" class="uc-stop-lo"/>
    </linearGradient>
    <radialGradient id="ucg-face-${uid}" cx=".5" cy=".38" r=".75">
      <stop offset="0" class="uc-stop-face-hi"/><stop offset="1" class="uc-stop-face-lo"/>
    </radialGradient>
    <linearGradient id="ucg-accent-${uid}" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#fff" stop-opacity=".85"/>
      <stop offset=".35" stop-color="var(--uc-accent)"/>
      <stop offset="1" stop-color="var(--uc-accent)"/>
    </linearGradient>
  </defs>`;
  const shadow = '<ellipse class="uc-shadow" cx="60" cy="143" rx="34" ry="6" fill="#020617" opacity=".3"/>';
  let body = '';
  if (skin === 'cyber-primate') {
    body = `
    <path class="uc-tail" d="M86 118q26 2 22-20" fill="none" stroke="#7a4a28" stroke-width="6" stroke-linecap="round"/>
    <g class="uc-arm uc-arm-l"><path d="M34 96q-16 8-14 26" fill="none" stroke="#4a2f1c" stroke-width="13" stroke-linecap="round"/>
      <circle cx="20" cy="124" r="8" fill="#c98a54"/></g>
    <g class="uc-arm uc-arm-r"><path d="M86 96q16 8 14 26" fill="none" stroke="#4a2f1c" stroke-width="13" stroke-linecap="round"/>
      <circle cx="100" cy="124" r="8" fill="#c98a54"/></g>
    <path d="M38 128h16v10H36q-4-5 2-10Zm28 0h16q6 5 2 10H66Z" fill="#1c2333"/>
    <path d="M36 92q24-12 48 0l4 34q-28 12-56 0Z" fill="url(#ucg-body-${uid})"/>
    <path d="M36 92q24-12 48 0l1 8q-25-11-50 0Z" fill="var(--uc-accent)" opacity=".9"/>
    <circle cx="60" cy="112" r="9" fill="#10131c" stroke="var(--uc-accent)" stroke-width="2.5"/>
    <path d="M55 112q5-6 10 0q-5 3-10 0Z" fill="var(--uc-accent)"/>
    <circle cx="24" cy="52" r="13" fill="#8a5a34"/><circle cx="24" cy="52" r="7" fill="#e8b07e"/>
    <circle cx="96" cy="52" r="13" fill="#8a5a34"/><circle cx="96" cy="52" r="7" fill="#e8b07e"/>
    <path d="M60 14q34 0 36 34 1 26-16 36-20 11-40 0Q23 74 24 48q2-34 36-34Z" fill="url(#ucg-face-${uid})"/>
    <path d="M60 14q34 0 36 34l-4 2q-2-24-32-24T28 50l-4-2q2-34 36-34Z" fill="#6b4226"/>
    <path d="M60 14V4" stroke="var(--uc-accent)" stroke-width="3.5" stroke-linecap="round"/>
    <circle class="uc-antenna-orb" cx="60" cy="4" r="4.5" fill="url(#ucg-accent-${uid})"/>
    <rect x="32" y="38" width="56" height="30" rx="15" fill="rgba(13,18,32,.28)"
      stroke="url(#ucg-accent-${uid})" stroke-width="3.5"/>
    <path d="M38 44q10-5 22-4" stroke="#fff" stroke-width="3" stroke-linecap="round" opacity=".55" fill="none"/>
    ${eye(...f.eyes[0], '#b45309')}${eye(...f.eyes[1], '#b45309')}
    ${brows(f, '#4a2c17')}${cheeks(f)}
    <ellipse cx="60" cy="66" rx="4" ry="2.6" fill="#a06a3e"/>
    ${mouth(f)}`;
  } else if (skin === 'royal-ant') {
    body = `
    <g class="uc-arm uc-arm-l"><path d="M36 100q-15 6-16 22" fill="none" stroke="#0d5c3d" stroke-width="11" stroke-linecap="round"/>
      <circle cx="20" cy="124" r="7" fill="#12805a"/></g>
    <g class="uc-arm uc-arm-r"><path d="M84 100q15 6 16 22" fill="none" stroke="#0d5c3d" stroke-width="11" stroke-linecap="round"/>
      <circle cx="100" cy="124" r="7" fill="#12805a"/></g>
    <path d="M42 130h13v8H40q-3-4 2-8Zm23 0h13q5 4 2 8H65Z" fill="#083d29"/>
    <ellipse cx="60" cy="118" rx="27" ry="20" fill="url(#ucg-body-${uid})"/>
    <path d="M36 110q24 10 48 0M38 122q22 9 44 0" fill="none" stroke="rgba(0,0,0,.28)" stroke-width="3"/>
    <path d="M30 96q30-14 60 0l-4 14q-26-10-52 0Z" fill="#7c2d4e"/>
    <path d="M30 96q30-14 60 0" fill="none" stroke="var(--uc-accent)" stroke-width="3"/>
    <path d="M42 34Q30 14 18 12M78 34q12-20 24-22" fill="none" stroke="#0d5c3d" stroke-width="4.5" stroke-linecap="round"/>
    <circle class="uc-antenna-orb" cx="17" cy="12" r="5" fill="url(#ucg-accent-${uid})"/>
    <circle class="uc-antenna-orb" cx="103" cy="12" r="5" fill="url(#ucg-accent-${uid})"/>
    <path d="M38 30l4-16 10 10 8-15 8 15 10-10 4 16q-22 7-44 0Z" fill="url(#ucg-accent-${uid})"
      stroke="#92600a" stroke-width="1.6" stroke-linejoin="round"/>
    <circle cx="60" cy="24" r="3.4" fill="#e11d63"/><circle cx="46" cy="27" r="2.4" fill="#38bdf8"/>
    <circle cx="74" cy="27" r="2.4" fill="#38bdf8"/>
    <path d="M60 30q32 0 33 30 1 24-15 33-18 10-36 0Q26 84 27 60q1-30 33-30Z" fill="url(#ucg-face-${uid})"/>
    <path d="M34 44q6-10 18-12" fill="none" stroke="#fff" stroke-width="4" stroke-linecap="round" opacity=".35"/>
    <path d="M40 84q-8 8-4 14M80 84q8 8 4 14" fill="none" stroke="#0d5c3d" stroke-width="5" stroke-linecap="round"/>
    ${eye(...f.eyes[0], '#047857')}${eye(...f.eyes[1], '#047857')}
    ${brows(f, '#063d29')}${cheeks(f)}${mouth(f)}`;
  } else if (skin === 'ghost-bot') {
    body = `
    <g class="uc-arm uc-arm-l"><path d="M34 92q-14 4-16 18" fill="none" stroke="#4c3a8f" stroke-width="11" stroke-linecap="round"/>
      <circle cx="18" cy="112" r="7" fill="#6d5bd0"/></g>
    <g class="uc-arm uc-arm-r"><path d="M86 92q14 4 16 18" fill="none" stroke="#4c3a8f" stroke-width="11" stroke-linecap="round"/>
      <circle cx="102" cy="112" r="7" fill="#6d5bd0"/></g>
    <path d="M60 8q30 16 32 52 1 34-8 62l-12-10-12 12-12-12-12 10q-9-28-8-62Q30 24 60 8Z"
      fill="url(#ucg-body-${uid})" stroke="var(--uc-accent)" stroke-width="2.6"/>
    <path d="M60 8q30 16 32 52" fill="none" stroke="#fff" stroke-width="3" opacity=".35" stroke-linecap="round"/>
    <path d="M34 34 22 22q14-2 18 8ZM86 34l12-12q-14-2-18 8Z" fill="#4c3a8f" stroke="var(--uc-accent)" stroke-width="2"/>
    <circle cx="60" cy="104" r="10" fill="#14102e" stroke="var(--uc-accent)" stroke-width="2.5"/>
    <path class="uc-core" d="M54 104h4l2-5 3 9 2-4h4" fill="none" stroke="var(--uc-accent)" stroke-width="2.4" stroke-linecap="round"/>
    ${eye(...f.eyes[0], '#0891b2')}${eye(...f.eyes[1], '#0891b2')}
    ${brows(f, '#c4b5fd')}${cheeks(f)}${mouth(f)}`;
  } else if (skin === 'cloud-terminal') {
    body = `
    <g class="uc-arm uc-arm-l"><path d="M32 100q-14 2-16 16" fill="none" stroke="#9fc9d6" stroke-width="11" stroke-linecap="round"/>
      <circle cx="16" cy="118" r="7.5" fill="#dff4f8"/></g>
    <g class="uc-arm uc-arm-r"><path d="M88 100q14 2 16 16" fill="none" stroke="#9fc9d6" stroke-width="11" stroke-linecap="round"/>
      <circle cx="104" cy="118" r="7.5" fill="#dff4f8"/></g>
    <path d="M42 128h14v9H40q-3-5 2-9Zm22 0h14q5 4 2 9H64Z" fill="#33566b"/>
    <path d="M44 104h32l3 26H41Z" fill="#5b87a0"/>
    <path d="M60 104l-5 8 5 18 5-18Z" fill="#14344d"/>
    <path d="M30 96q-18-4-16-22 1-14 16-18 0-20 20-24 16-8 30 2 18 0 22 16 14 6 10 20-3 13-18 14l2 12q-33 8-66 0Z"
      fill="url(#ucg-face-${uid})"/>
    <path d="M34 52q2-12 14-16" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" opacity=".8"/>
    <rect x="33" y="46" width="54" height="42" rx="13" fill="#0b2436" stroke="var(--uc-accent)" stroke-width="2.6"/>
    <text x="41" y="82" font-family="ui-monospace,monospace" font-size="11" font-weight="700" fill="var(--uc-accent)">&gt;_</text>
    ${eye(...f.eyes[0], '#0e7490')}${eye(...f.eyes[1], '#0e7490')}
    ${brows(f, '#a5f3fc')}${cheeks(f)}${mouth(f)}`;
  } else { /* shellback-tortoise */
    body = `
    <g class="uc-arm uc-arm-l"><path d="M30 96q-15 6-15 22" fill="none" stroke="#1e7a4c" stroke-width="12" stroke-linecap="round"/>
      <circle cx="15" cy="120" r="7.5" fill="#2e9e66"/></g>
    <g class="uc-arm uc-arm-r"><path d="M90 96q15 6 15 22" fill="none" stroke="#1e7a4c" stroke-width="12" stroke-linecap="round"/>
      <circle cx="105" cy="120" r="7.5" fill="#2e9e66"/></g>
    <path d="M40 130h15v8H38q-3-4 2-8Zm25 0h15q5 4 2 8H65Z" fill="#14532d"/>
    <path d="M18 118q-4-44 42-46 46 2 42 46-42 16-84 0Z" fill="url(#ucg-body-${uid})"
      stroke="var(--uc-accent)" stroke-width="2.6"/>
    <path d="M60 74l22 12v20L60 118 38 106V86Z" fill="rgba(255,255,255,.08)" stroke="var(--uc-accent)" stroke-width="2"/>
    <path d="M38 86 18 96m64-10 20 10M60 118v14" stroke="var(--uc-accent)" stroke-width="2" opacity=".8"/>
    <path d="M34 84q4-8 14-10" fill="none" stroke="#fff" stroke-width="4" stroke-linecap="round" opacity=".3"/>
    <path d="M60 14q26 0 27 26 1 20-12 28-15 9-30 0Q32 60 33 40q1-26 27-26Z" fill="url(#ucg-face-${uid})"/>
    <path d="M33 34q27-12 54 0l-2 9q-25-11-50 0Z" fill="url(#ucg-accent-${uid})"/>
    <path d="M87 36q12 2 10 14l-8-4Z" fill="var(--uc-accent)"/>
    ${eye(...f.eyes[0], '#15803d')}${eye(...f.eyes[1], '#15803d')}
    ${brows(f, '#14532d')}${cheeks(f)}${mouth(f)}`;
  }
  return `<svg class="uc-art-svg uc-skin-${skin}" viewBox="0 0 120 150" aria-hidden="true" focusable="false">
    ${defs}${shadow}<g class="uc-body">${body}</g>${fx(f)}</svg>`;
}


/* ---------- DOM ---------- */
const root = document.createElement('aside');
root.className = 'universe-companion';
root.setAttribute('aria-label', 'Universe Companion');
root.innerHTML = `<style>
.universe-companion{position:fixed;right:36px;bottom:36px;z-index:60;
  pointer-events:none;font:12px/1.35 system-ui,sans-serif;color:#f8fafc;
  --uc-look-x:0px;--uc-look-y:0px}
.universe-companion.uc-placed{right:auto;bottom:auto;
  left:var(--uc-x);top:var(--uc-y)}
.uc-dock{position:relative;display:flex;align-items:flex-end;gap:8px}
.uc-pet{position:relative;width:var(--uc-size,128px);height:calc(var(--uc-size,128px)*1.25);
  padding:0;border:0;background:transparent;cursor:grab;pointer-events:auto;touch-action:none;
  user-select:none;-webkit-user-select:none;-webkit-tap-highlight-color:transparent;
  filter:drop-shadow(0 12px 16px rgba(0,0,0,.45));transition:filter .3s ease}
/* grounding: accent halo behind + soft ground shadow that breathes with
   the float, so the pet sits IN the scene instead of pasted on it */
.uc-pet::before{content:"";position:absolute;inset:4% -10% 0;z-index:0;pointer-events:none;
  background:radial-gradient(ellipse at 50% 60%,var(--uc-accent) 0%,transparent 62%);
  opacity:.15;filter:blur(12px)}
.uc-pet::after{content:"";position:absolute;left:13%;right:13%;bottom:-3px;height:17px;z-index:0;
  pointer-events:none;border-radius:50%;filter:blur(3px);
  background:radial-gradient(ellipse at center,rgba(0,0,0,.58),transparent 68%);
  animation:uc-ground 3.6s ease-in-out infinite}
.uc-art{position:relative;z-index:1;animation:uc-float 3.6s ease-in-out infinite;
  transition:transform .18s ease;will-change:transform}
.uc-pet[data-state="sleeping"] .uc-art{animation:uc-float-soft 4.8s ease-in-out infinite}
.uc-pet[data-state="sleeping"]::after{animation-duration:4.8s}
.uc-pet[data-state="working"] .uc-art{animation-duration:1.8s}
.uc-pet[data-state="alert"] .uc-art{animation:none}
.uc-pet.uc-dragging{cursor:grabbing;filter:drop-shadow(0 22px 22px rgba(0,0,0,.55))}
.uc-pet.uc-dragging .uc-art{animation:none;transform:scale(1.05) rotate(-2deg)}
.uc-pet.uc-dragging::after{animation:none;transform:scaleX(.78);opacity:.6}
.uc-pet:active{cursor:grabbing}
.uc-pet:focus-visible{outline:2px solid var(--uc-accent);outline-offset:3px;border-radius:14px}
.uc-pet svg{display:block;width:100%;height:100%;overflow:visible}
.uc-body{transform-origin:60px 140px;animation:uc-breathe 3.6s ease-in-out infinite}
.uc-shadow{transform-origin:60px 143px;animation:uc-shadow 3.6s ease-in-out infinite}
.uc-arm{transform-box:fill-box;transform-origin:50% 8%;transition:transform .5s ease}
.uc-pupil{transform:translate(var(--uc-look-x),var(--uc-look-y));transition:transform .25s ease-out}
.uc-eye{transform-box:fill-box;transform-origin:center;transition:transform .09s ease-in}
.uc-pet.uc-blinking .uc-eye{transform:scaleY(.08)}
.uc-brow{transition:transform .3s ease}
.uc-cheek{transition:opacity .3s ease}
.uc-mouth{transition:fill .3s ease}
.uc-fx{opacity:0;transition:opacity .3s ease;pointer-events:none}
.uc-stop-hi{stop-color:#3b4a63}.uc-stop-lo{stop-color:#141b2a}
.uc-stop-face-hi{stop-color:#e8b07e}.uc-stop-face-lo{stop-color:#b97c46}
.uc-skin-royal-ant .uc-stop-hi{stop-color:#1a9e6e}
.uc-skin-royal-ant .uc-stop-lo{stop-color:#0a4d33}
.uc-skin-royal-ant .uc-stop-face-hi{stop-color:#2fbf8a}
.uc-skin-royal-ant .uc-stop-face-lo{stop-color:#0f7a52}
.uc-skin-ghost-bot .uc-stop-hi{stop-color:#6d5bd0}
.uc-skin-ghost-bot .uc-stop-lo{stop-color:#2a1f5e}
.uc-skin-cloud-terminal .uc-stop-face-hi{stop-color:#ffffff}
.uc-skin-cloud-terminal .uc-stop-face-lo{stop-color:#bfe3ee}
.uc-skin-shellback-tortoise .uc-stop-hi{stop-color:#1e7a4c}
.uc-skin-shellback-tortoise .uc-stop-lo{stop-color:#0b3d26}
.uc-skin-shellback-tortoise .uc-stop-face-hi{stop-color:#4cc084}
.uc-skin-shellback-tortoise .uc-stop-face-lo{stop-color:#1e7a4c}
/* states */
.uc-pet[data-state="working"] .uc-body{animation:uc-work-bob .9s ease-in-out infinite}
.uc-pet[data-state="working"] .uc-arm-l{animation:uc-tap .45s ease-in-out infinite alternate}
.uc-pet[data-state="working"] .uc-arm-r{animation:uc-tap .45s ease-in-out -.22s infinite alternate}
.uc-pet[data-state="working"] .uc-brow-l{transform:translateY(2.5px) rotate(7deg)}
.uc-pet[data-state="working"] .uc-brow-r{transform:translateY(2.5px) rotate(-7deg)}
.uc-pet[data-state="working"] .uc-fx-ring{opacity:1;transform-origin:60px 72px;animation:uc-spin 1.6s linear infinite}
.uc-pet[data-state="working"] .uc-antenna-orb{animation:uc-pulse 1s ease-in-out infinite}
.uc-pet[data-state="success"] .uc-body{animation:uc-celebrate .55s cubic-bezier(.28,1.6,.5,1) 3}
.uc-pet[data-state="success"] .uc-cheek{opacity:.65}
.uc-pet[data-state="success"] .uc-fx-sparkles{opacity:1;animation:uc-sparkle .8s ease-in-out infinite alternate}
.uc-pet[data-state="success"] .uc-mouth{fill:#7c2d12}
.uc-pet[data-state="concerned"] .uc-body{animation:uc-shiver .5s ease-in-out 2}
.uc-pet[data-state="concerned"] .uc-brow-l{transform:translateY(-2px) rotate(-12deg)}
.uc-pet[data-state="concerned"] .uc-brow-r{transform:translateY(-2px) rotate(12deg)}
.uc-pet[data-state="concerned"] .uc-fx-sweat{opacity:1;animation:uc-drip 1.1s ease-in infinite}
.uc-pet[data-state="surprised"] .uc-body{animation:uc-startle .45s cubic-bezier(.28,1.8,.5,1) 1}
.uc-pet[data-state="surprised"] .uc-eye{transform:scale(1.18)}
.uc-pet[data-state="surprised"] .uc-brow-l,.uc-pet[data-state="surprised"] .uc-brow-r{transform:translateY(-5px)}
.uc-pet[data-state="surprised"] .uc-mouth{fill:#7c2d12}
.uc-pet[data-state="sleeping"] .uc-body{animation:uc-sleep-breathe 4.8s ease-in-out infinite}
.uc-pet[data-state="sleeping"] .uc-eye{transform:scaleY(.1)}
.uc-pet[data-state="sleeping"] .uc-fx-zzz{opacity:1}
.uc-pet[data-state="sleeping"] .uc-z1{animation:uc-zfloat 2.4s ease-in-out infinite}
.uc-pet[data-state="sleeping"] .uc-z2{animation:uc-zfloat 2.4s ease-in-out .7s infinite}
.uc-pet[data-state="alert"] .uc-body{animation:uc-alert-shake .4s ease-in-out infinite}
.uc-pet[data-state="alert"] .uc-eye{transform:scale(1.22)}
.uc-pet[data-state="alert"] .uc-fx-alert{opacity:1;animation:uc-pulse .7s ease-in-out infinite}
.uc-pet[data-state="alert"]{filter:drop-shadow(0 0 14px rgba(251,113,133,.55))}
@keyframes uc-breathe{50%{transform:translateY(-3.5px) scale(1.016,.987)}}
@keyframes uc-float{50%{transform:translateY(-6px)}}
@keyframes uc-float-soft{50%{transform:translateY(-3px)}}
@keyframes uc-ground{50%{transform:scaleX(.84);opacity:.62}}
@keyframes uc-poke{0%{transform:translateY(0) scale(1.07,.9)}
  45%{transform:translateY(calc(var(--uc-poke-h,12px)*-1)) scale(.95,1.06)}
  100%{transform:translateY(0) scale(1,1)}}
@keyframes uc-dizzy{25%{transform:rotate(-7deg)}55%{transform:rotate(6deg)}
  80%{transform:rotate(-3deg)}}
@keyframes uc-heart-rise{0%{transform:translate(0,0) scale(.6) rotate(0);opacity:0}
  18%{opacity:1}100%{transform:translate(var(--hx,0px),-72px) scale(1.15)
  rotate(var(--hr,10deg));opacity:0}}
@keyframes uc-stretch{30%,70%{transform:translateY(-4px) scale(.97,1.07)}}
@keyframes uc-wave{from{transform:rotate(-148deg)}to{transform:rotate(-112deg)}}
@keyframes uc-sleep-breathe{50%{transform:translateY(-1.5px) scale(1.02,.985)}}
@keyframes uc-shadow{50%{transform:scaleX(.92);opacity:.4}}
@keyframes uc-work-bob{50%{transform:translateY(-3px) rotate(-1.2deg)}}
@keyframes uc-tap{from{transform:rotate(-14deg)}to{transform:rotate(16deg)}}
@keyframes uc-spin{to{transform:rotate(360deg)}}
@keyframes uc-pulse{50%{opacity:.45}}
@keyframes uc-celebrate{0%{transform:translateY(0) scale(1.06,.9)}
  45%{transform:translateY(-16px) scale(.96,1.05)}100%{transform:translateY(0) scale(1.03,.97)}}
@keyframes uc-shiver{25%{transform:translateX(-2px)}75%{transform:translateX(2px)}}
@keyframes uc-startle{40%{transform:translateY(-10px) scale(.95,1.07)}}
@keyframes uc-alert-shake{25%{transform:rotate(-2.4deg)}75%{transform:rotate(2.4deg)}}
@keyframes uc-sparkle{from{transform:scale(.9);opacity:.7}to{transform:scale(1.08);opacity:1}}
@keyframes uc-drip{0%{transform:translateY(0);opacity:0}25%{opacity:1}100%{transform:translateY(14px);opacity:0}}
@keyframes uc-zfloat{50%{transform:translateY(-6px);opacity:.45}}
.uc-pet.uc-poking .uc-body{animation:uc-poke .6s cubic-bezier(.28,1.6,.5,1) 1}
.uc-pet.uc-poking-dizzy .uc-body{animation:uc-dizzy .8s ease-in-out 1}
.uc-pet.uc-poking .uc-cheek,.uc-pet.uc-poking-dizzy .uc-cheek{opacity:.7}
.uc-heart{position:absolute;bottom:58%;z-index:4;width:16px;height:16px;
  pointer-events:none;animation:uc-heart-rise 1.15s ease-out forwards}
.uc-heart svg{display:block;width:100%;height:100%}
.uc-pet.uc-act-stretch .uc-body{animation:uc-stretch 1.6s ease-in-out 1}
.uc-pet.uc-act-stretch .uc-arm-l{transform:rotate(138deg)}
.uc-pet.uc-act-stretch .uc-arm-r{transform:rotate(-138deg)}
.uc-pet.uc-act-wave .uc-arm-r{animation:uc-wave .42s ease-in-out 3 alternate}
.uc-pet.uc-act-yawn .uc-eye{transform:scaleY(.16)}
.uc-pet.uc-act-yawn .uc-mouth{fill:#7c2d12}
/* chrome */
.uc-pill{position:absolute;right:calc(100% + 8px);bottom:0;display:flex;align-items:center;gap:5px;
  padding:6px;border:1px solid #ffffff24;border-radius:999px;background:#080c14ed;
  box-shadow:0 8px 25px #0008;opacity:0;transform:translateX(5px);transition:.18s;
  pointer-events:none;white-space:nowrap}
.universe-companion:hover .uc-pill,.universe-companion:focus-within .uc-pill{
  opacity:1;transform:none;pointer-events:auto}
.universe-companion.uc-flip-x .uc-pill{right:auto;left:calc(100% + 8px);
  transform:translateX(-5px)}
.universe-companion.uc-flip-x:hover .uc-pill,
.universe-companion.uc-flip-x:focus-within .uc-pill{transform:none}
.universe-companion.uc-flip-x .uc-customize{right:auto;left:0}
.universe-companion.uc-flip-x .uc-bubble{right:auto;left:0}
.universe-companion.uc-flip-x .uc-bubble:after{right:auto;left:38px}
.uc-pill button{border:0;border-radius:999px;background:#ffffff0b;color:#e5e7eb;
  padding:6px 8px;font:700 9px system-ui;cursor:pointer}
.uc-pill button:hover{background:#ffffff20;color:var(--uc-accent)}
.uc-tuck{position:absolute;top:-7px;right:-7px;width:22px;height:22px;border:1px solid #ffffff30;
  border-radius:50%;background:#111827;color:#fff;cursor:pointer;pointer-events:auto;
  display:grid;place-items:center;padding:0;line-height:1;z-index:2}
.uc-customize{position:absolute;right:0;bottom:calc(100% + 9px);display:none;width:248px;
  padding:12px;border:1px solid #ffffff26;border-radius:13px;background:#0b111cf5;
  box-shadow:0 14px 45px #000b;pointer-events:auto}
.uc-customize.is-open{display:grid;gap:10px}
.uc-customize.uc-flip-y{bottom:auto;top:calc(100% + 9px)}
.uc-customize label{display:flex;align-items:center;justify-content:space-between;gap:8px;
  color:#cbd5e1;font-size:10px}
.uc-customize select,.uc-customize input{max-width:120px;background:#111827;color:#f8fafc;
  border:1px solid #ffffff25;border-radius:7px;padding:5px}
.uc-customize input[type=color]{width:38px;height:26px;padding:2px}
.uc-skins{display:grid;grid-template-columns:repeat(5,1fr);gap:5px}
.uc-skin-btn{border:1.5px solid #ffffff1f;border-radius:9px;background:#11182788;padding:3px 1px 1px;
  cursor:pointer;display:grid;justify-items:center;gap:1px;color:#94a3b8;font:600 6.5px system-ui}
.uc-skin-btn svg{width:34px;height:42px;overflow:visible}
.uc-skin-btn:hover{border-color:#ffffff55}
.uc-skin-btn[aria-checked="true"]{border-color:var(--uc-accent);color:#f8fafc;
  box-shadow:0 0 0 1px var(--uc-accent) inset}
.uc-exprs{display:flex;flex-wrap:wrap;gap:4px}
.uc-exprs button{border:1px solid #ffffff22;border-radius:999px;background:#ffffff0b;color:#e5e7eb;
  padding:4px 8px;font:600 9px system-ui;cursor:pointer;text-transform:capitalize}
.uc-exprs button:hover{border-color:var(--uc-accent);color:var(--uc-accent)}
.uc-hidden{display:none!important}
.uc-label{position:absolute;right:2px;bottom:-16px;opacity:0;
  white-space:nowrap;color:#cbd5e1;font-size:8px;transition:.15s}
.universe-companion:hover .uc-label{opacity:1}
.uc-bubble{position:absolute;right:0;bottom:calc(100% + 10px);
  max-width:min(260px,80vw);width:max-content;padding:9px 12px;border:1px solid var(--uc-accent);
  border-radius:12px;background:#080e0bf5;color:#fff;font-size:11px;font-weight:700;
  line-height:1.45;box-shadow:0 5px 24px #000d;pointer-events:none;z-index:3}
.uc-bubble[hidden]{display:none!important}
.uc-bubble:after{content:"";position:absolute;right:38px;top:100%;border:7px solid transparent;
  border-top-color:#080e0b}
.uc-bubble.flip{bottom:auto;top:calc(100% + 10px)}
.uc-bubble.flip:after{top:auto;bottom:100%;border-top-color:transparent;border-bottom-color:#080e0b}
.uc-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media(prefers-reduced-motion:reduce){
  .uc-body,.uc-shadow,.uc-arm,.uc-fx,.uc-art,.uc-pet::after,.uc-heart,
  .uc-pet[data-state] .uc-body,.uc-pet[data-state] .uc-art{animation:none!important}
  .uc-pupil,.uc-eye,.uc-brow,.uc-cheek,.uc-mouth,.uc-art,.uc-arm,.uc-pet{
    transition:none!important}}
</style>
<div class="uc-dock">
  <div class="uc-pill">
    <button data-action="social">Social ↗</button>
    <button data-action="customize" aria-expanded="false">Customize</button>
    <button data-action="reset" title="Back to the bottom-right corner">Reset spot</button>
    <button data-action="off" title="Remove the companion pet (re-enable from the top bar)">Turn off</button>
  </div>
  <div class="uc-customize" role="dialog" aria-label="Customize Universe Companion">
    <label>Companion pet<select data-setting="enabled">
      <option value="on">On</option><option value="off">Off — remove pet</option></select></label>
    <div class="uc-skins" role="radiogroup" aria-label="Skin"></div>
    <label>Accent<input data-setting="accent" type="color"></label>
    <label>Scale<select data-setting="scale">
      <option value="small">Small</option><option value="medium">Medium</option>
      <option value="large">Large</option></select></label>
    <label>Speech bubbles<select data-setting="chatter">
      <option value="on">On</option><option value="off">Muted</option></select></label>
    <label>Preview expression</label>
    <div class="uc-exprs"></div>
  </div>
  <div class="uc-pet" role="button" tabindex="0"
       aria-label="Universe Companion. Click to say hi, drag to move, R resets position, T turns the pet off."
       title="Click to say hi · drag to move · double-click to celebrate · R reset spot · T turn off">
    <div class="uc-bubble" hidden></div>
    <div class="uc-art"></div>
    <span class="uc-label"></span>
    <button type="button" class="uc-tuck" aria-label="Turn companion pet off" title="Turn companion pet off">×</button>
  </div>
  <span class="uc-sr" role="status" aria-live="polite"></span>
</div>`;
/* Root is appended only while enabled (see reflectEnabled). */

const pet = root.querySelector('.uc-pet');
const art = root.querySelector('.uc-art');
const custom = root.querySelector('.uc-customize');
const bubble = root.querySelector('.uc-bubble');
const sr = root.querySelector('.uc-sr');
let bubbleTimer = null;
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

function renderArt() {
  art.innerHTML = characterSVG(settings.skin);
  pet.dataset.skin = settings.skin;
  pet.dataset.state = state;
  const m = art.querySelector('.uc-mouth');
  if (m) m.setAttribute('d', mouthPath(settings.skin, state));
  root.querySelector('.uc-label').textContent = NAMES[settings.skin];
}
function renderSkinPicker() {
  const wrap = root.querySelector('.uc-skins');
  wrap.innerHTML = '';
  for (const skin of SKINS) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'uc-skin-btn';
    b.setAttribute('role', 'radio');
    b.setAttribute('aria-checked', String(skin === settings.skin));
    b.setAttribute('aria-label', SHORT[skin]);
    b.dataset.skinChoice = skin;
    b.innerHTML = characterSVG(skin) + '<span>' + SHORT[skin].split(' ').pop() + '</span>';
    b.addEventListener('click', () => {
      settings.skin = skin;
      settings.accent = ACCENTS[skin];
      root.querySelector('[data-setting="accent"]').value = settings.accent;
      save(); renderArt(); renderSkinPicker();
      say(IDLE_CHATTER[skin][0]);
    });
    wrap.append(b);
  }
}
function renderExprButtons() {
  const wrap = root.querySelector('.uc-exprs');
  wrap.innerHTML = '';
  for (const st of STATES) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = st;
    b.addEventListener('click', () => previewState(st));
    wrap.append(b);
  }
}
const sizePx = () => SIZES[settings.scale] || SIZES.medium;
/* Visible viewport: clientWidth/clientHeight exclude the classic
   scrollbar that innerWidth/100vw include. Using innerWidth placed
   the pet's right edge (plus halo overflow) under the desktop
   webview scrollbar — the reported right-edge clipping. */
const viewSize = () => ({
  w: document.documentElement.clientWidth || innerWidth,
  h: document.documentElement.clientHeight || innerHeight,
});
function apply() {
  const size = sizePx();
  const view = viewSize();
  const pos = resolvePosition(settings, view.w, view.h, size);
  if (settings.moved) { settings.x = pos.x; settings.y = pos.y; }
  root.style.setProperty('--uc-size', size + 'px');
  root.style.setProperty('--uc-accent', settings.accent || ACCENTS[settings.skin]);
  root.style.setProperty('--uc-x', pos.x + 'px');
  root.style.setProperty('--uc-y', pos.y + 'px');
  root.classList.add('uc-placed');
  root.classList.toggle('uc-hidden', !settings.enabled || !!settings.tucked);
  root.classList.toggle('uc-flip-x', pos.x < 360);
  custom.classList.toggle('uc-flip-y', pos.y < 380);
  pet.dataset.state = state;
  bubble.classList.toggle('flip', pos.y < 120);
}
function save() {
  try { localStorage.setItem(KEY, JSON.stringify(settings)); } catch { /* private mode */ }
  apply();
}
function say(line, force) {
  if (!line || !settings.enabled) return;
  if (force) sr.textContent = line;      /* direct interaction: always announced */
  if (!settings.chatter) return;         /* muted: no bubble, ever */
  bubble.textContent = line;
  bubble.hidden = false;
  if (!force) sr.textContent = line;
  clearTimeout(bubbleTimer);
  bubbleTimer = setTimeout(() => { bubble.hidden = true; }, 6500);
}
/* Morph the mouth between expressions (uniform path structure) instead
   of hard-swapping; brows/eyes/cheeks/fx crossfade via CSS transitions. */
let mouthAnim = 0;
const mouthNums = (d) => (String(d).match(/-?\d*\.?\d+/g) || []).map(Number);
function morphMouth(target) {
  const m = art.querySelector('.uc-mouth');
  if (!m) return;
  const from = mouthNums(m.getAttribute('d'));
  const to = mouthNums(target);
  cancelAnimationFrame(mouthAnim);
  if (reducedMotion.matches || from.length !== to.length || !from.length) {
    m.setAttribute('d', target);
    return;
  }
  const t0 = performance.now();
  const frame = (t) => {
    const k = Math.min(1, (t - t0) / 300);
    const e = 1 - Math.pow(1 - k, 3);
    const n = from.map((v, i) => +(v + (to[i] - v) * e).toFixed(2));
    m.setAttribute('d',
      `M${n[0]} ${n[1]}Q${n[2]} ${n[3]} ${n[4]} ${n[5]}Q${n[6]} ${n[7]} ${n[8]} ${n[9]}Z`);
    if (k < 1) mouthAnim = requestAnimationFrame(frame);
  };
  mouthAnim = requestAnimationFrame(frame);
}
function setState(next, line) {
  const normalized = LEGACY[next] || next;
  if (!STATES.includes(normalized)) return;
  const changed = normalized !== state;
  state = normalized;
  pet.dataset.state = state;
  morphMouth(mouthPath(settings.skin, state));
  pet.setAttribute('aria-label',
    `${NAMES[settings.skin]} — ${state}. Click to say hi, drag to move, ` +
    'R resets position, T turns the pet off.');
  if (line && line !== lastLine) { lastLine = line; say(line); }
  else if (changed && !line) sr.textContent = `${NAMES[settings.skin]} is ${state}.`;
  if (window.parent !== window)
    window.parent.postMessage({ type: 'universe-companion-state', state }, '*');
}
function previewState(st) {
  previewUntil = Date.now() + 6000;
  const lines = { idle: 'Just vibing.', working: 'Scanning characters…',
    success: 'Daily Login complete ✓', concerned: 'Stuck? Retrying in 2m.',
    surprised: 'Popup dismissed!', sleeping: 'zZz…', alert: 'Incoming threat!' };
  setState(st, lines[st]);
}

/* ---------- interaction ---------- */
const POKE_LINES = {
  hello: ['Hey, Boss!', '*happy chirp*', 'Reporting for duty!', 'You rang?'],
  happy: ['Hehe, that tickles!', 'Best boss ever.', 'Again! Again!'],
  excited: ["Okay, I'm awake! I'm awake!", 'Zoomies incoming!', 'Wheee!'],
  dizzy: ['Whoa… the nest is spinning.', 'Mercy! Mercy!', 'I see stars…'],
};
let pokeCount = 0;
let pokeWindowUntil = 0;
let pokeTimer = null;
let suppressClickUntil = 0;

function spawnHearts(count) {
  if (reducedMotion.matches) return;
  const colors = ['#fb7185', 'var(--uc-accent)', '#fda4af'];
  for (let i = 0; i < count; i++) {
    const h = document.createElement('span');
    h.className = 'uc-heart';
    h.setAttribute('aria-hidden', 'true');
    h.style.left = (34 + Math.random() * 34) + '%';
    h.style.setProperty('--hx', (Math.random() * 56 - 28).toFixed(0) + 'px');
    h.style.setProperty('--hr', (Math.random() * 36 - 18).toFixed(0) + 'deg');
    h.style.animationDelay = (i * 70) + 'ms';
    h.innerHTML = '<svg viewBox="0 0 24 24"><path fill="' +
      colors[i % colors.length] +
      '" d="M12 21s-7.5-4.9-10-9.3C.4 8.6 2.3 5 5.7 5c2 0 3.4 1.1 4.3 2.4' +
      'l2 2.8 2-2.8C15 6.1 16.4 5 18.3 5c3.4 0 5.3 3.6 3.7 6.7C19.5 16.1 12 21 12 21Z"/></svg>';
    pet.append(h);
    setTimeout(() => h.remove(), 1500 + i * 70);
  }
}
/* Click = say hi. Rapid pokes escalate; poking a sleeping pet wakes it. */
function poke() {
  if (state === 'sleeping') {
    previewUntil = Date.now() + 4000;
    setState('idle');
    spawnHearts(2);
    say('Mm? Five more minutes…', true);
    return;
  }
  const now = Date.now();
  pokeCount = now < pokeWindowUntil ? pokeCount + 1 : 1;
  pokeWindowUntil = now + 2500;
  const tier = pokeTier(pokeCount);
  const heights = { hello: 12, happy: 18, excited: 26, dizzy: 6 };
  pet.style.setProperty('--uc-poke-h', heights[tier] + 'px');
  pet.classList.remove('uc-poking', 'uc-poking-dizzy');
  void pet.offsetWidth;               /* restart the bounce animation */
  pet.classList.add(tier === 'dizzy' ? 'uc-poking-dizzy' : 'uc-poking');
  clearTimeout(pokeTimer);
  pokeTimer = setTimeout(() =>
    pet.classList.remove('uc-poking', 'uc-poking-dizzy'), 850);
  spawnHearts({ hello: 3, happy: 5, excited: 7, dizzy: 2 }[tier]);
  const lines = POKE_LINES[tier];
  say(lines[Math.floor(Math.random() * lines.length)], true);
}
function resetPosition() {
  settings.moved = false;
  settings.x = null;
  settings.y = null;
  save();
  say('Back to my corner!', true);
}

root.addEventListener('click', (event) => {
  const action = event.target.closest('[data-action]')?.dataset.action;
  if (action === 'social')
    window.open('https://accountmaster.pages.dev/#members?universe=command',
      '_blank', 'noopener,noreferrer');
  if (action === 'customize') {
    const open = custom.classList.toggle('is-open');
    event.target.closest('[data-action]').setAttribute('aria-expanded', String(open));
  }
  if (action === 'reset') resetPosition();
  if (action === 'off' || action === 'tuck') setEnabled(false);
});
root.querySelector('.uc-tuck').addEventListener('click', () => setEnabled(false));
pet.addEventListener('click', (event) => {
  if (event.target.closest('.uc-tuck')) return;
  if (Date.now() < suppressClickUntil) return;   /* it was a drag, not a click */
  poke();
});
pet.addEventListener('dblclick', () => { pokeCount = 0; previewState('success'); });
pet.addEventListener('keydown', (event) => {
  const key = event.key.toLowerCase();
  if (key === 't') setEnabled(false);
  if (key === 'r') resetPosition();
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault(); poke();
  }
});
/* No global key re-enables the pet: default-off must stay off until the
   user deliberately clicks a Companion Pet toggle. (A stray 't' press
   on the deck must not bring back an overlay they removed.) */
function syncSettingControls() {
  root.querySelectorAll('[data-setting]').forEach((control) => {
    const key = control.dataset.setting;
    control.value = key === 'chatter' ? (settings.chatter ? 'on' : 'off')
      : key === 'enabled' ? (settings.enabled ? 'on' : 'off')
      : (settings[key] || control.value);
  });
}
root.querySelectorAll('[data-setting]').forEach((control) => {
  const key = control.dataset.setting;
  control.addEventListener('change', () => {
    if (key === 'enabled') { setEnabled(control.value === 'on'); return; }
    if (key === 'chatter') settings.chatter = control.value === 'on';
    else settings[key] = control.value;
    save();
  });
});
syncSettingControls();
/* Drag with a click threshold: under DRAG_THRESHOLD_PX the press stays a
   click (poke); past it, the pet follows the pointer (mouse or touch),
   clamped inside the viewport, snapping to edges on release. */
pet.addEventListener('pointerdown', (event) => {
  if (event.target.closest('.uc-tuck') || (event.button && event.button !== 0))
    return;
  const r = pet.getBoundingClientRect();
  drag = { x: event.clientX, y: event.clientY, startX: r.left, startY: r.top,
           active: false };
  try { pet.setPointerCapture(event.pointerId); } catch { /* older engines */ }
});
pet.addEventListener('pointermove', (event) => {
  if (!drag) return;
  const dx = event.clientX - drag.x;
  const dy = event.clientY - drag.y;
  if (!drag.active && !isDrag(dx, dy)) return;
  if (!drag.active) {
    drag.active = true;
    settings.moved = true;
    pet.classList.add('uc-dragging');
  }
  const view = viewSize();
  const pos = clampPosition(drag.startX + dx, drag.startY + dy,
    view.w, view.h, sizePx());
  settings.x = pos.x;
  settings.y = pos.y;
  apply();
});
function endDrag() {
  if (!drag) return;
  const wasActive = drag.active;
  drag = null;
  pet.classList.remove('uc-dragging');
  if (wasActive) {
    const view = viewSize();
    const pos = snapPosition(settings.x, settings.y,
      view.w, view.h, sizePx());
    settings.x = pos.x;
    settings.y = pos.y;
    suppressClickUntil = Date.now() + 250;
    save();
  }
}
pet.addEventListener('pointerup', endDrag);
pet.addEventListener('pointercancel', endDrag);
window.addEventListener('resize', apply);


/* Eye tracking: pupils drift slightly toward the cursor. */
let lookRaf = 0;
let lookOverrideUntil = 0;   /* idle look-around briefly outranks cursor */
window.addEventListener('pointermove', (event) => {
  if (reducedMotion.matches || !settings.enabled || settings.tucked || document.hidden || lookRaf ||
      Date.now() < lookOverrideUntil) return;
  lookRaf = requestAnimationFrame(() => {
    lookRaf = 0;
    const r = pet.getBoundingClientRect();
    const dx = event.clientX - (r.left + r.width / 2);
    const dy = event.clientY - (r.top + r.height / 3);
    const len = Math.hypot(dx, dy) || 1;
    root.style.setProperty('--uc-look-x', (dx / len * 2.2).toFixed(2) + 'px');
    root.style.setProperty('--uc-look-y', (dy / len * 1.8).toFixed(2) + 'px');
  });
}, { passive: true });

/* Randomized blinking; paused when hidden/tucked/sleeping. */
(function blinkLoop() {
  setTimeout(() => {
    if (!document.hidden && settings.enabled && !settings.tucked && state !== 'sleeping' &&
        !reducedMotion.matches) {
      pet.classList.add('uc-blinking');
      setTimeout(() => pet.classList.remove('uc-blinking'), 130);
      if (Math.random() < 0.18)
        setTimeout(() => {
          pet.classList.add('uc-blinking');
          setTimeout(() => pet.classList.remove('uc-blinking'), 130);
        }, 260);
    }
    blinkLoop();
  }, 2200 + Math.random() * 3600);
})();

/* Idle life: every ~9-23s one sparse, gentle action while idle —
   look around, stretch, yawn, wave, or (rarely, >=90s apart) chatter.
   Paused when hidden/tucked/reduced-motion/previewing/dragging. */
let lastChatterAt = 0;
function idleAction() {
  const act = pickIdleAction(Math.random());
  if (act === 'look' || (act === 'chatter' &&
      (Date.now() - lastChatterAt < 90000 || !settings.chatter))) {
    lookOverrideUntil = Date.now() + 1700;
    root.style.setProperty('--uc-look-x',
      ((Math.random() * 2 - 1) * 3).toFixed(2) + 'px');
    root.style.setProperty('--uc-look-y',
      ((Math.random() * 2 - 1) * 2).toFixed(2) + 'px');
    setTimeout(() => {
      if (Date.now() >= lookOverrideUntil) {
        root.style.setProperty('--uc-look-x', '0px');
        root.style.setProperty('--uc-look-y', '0px');
      }
    }, 1750);
  } else if (act === 'stretch' || act === 'wave') {
    pet.classList.add('uc-act-' + act);
    setTimeout(() => pet.classList.remove('uc-act-' + act),
      act === 'stretch' ? 1650 : 1350);
  } else if (act === 'yawn') {
    pet.classList.add('uc-act-yawn');
    morphMouth(mouthPath(settings.skin, 'yawn'));
    setTimeout(() => {
      pet.classList.remove('uc-act-yawn');
      if (state === 'idle') morphMouth(mouthPath(settings.skin, state));
    }, 1500);
  } else {   /* chatter */
    lastChatterAt = Date.now();
    const lines = IDLE_CHATTER[settings.skin];
    say(lines[Math.floor(Math.random() * lines.length)]);
  }
}
(function idleLoop() {
  setTimeout(() => {
    if (!document.hidden && settings.enabled && !settings.tucked && !reducedMotion.matches &&
        state === 'idle' && Date.now() >= previewUntil && !drag)
      idleAction();
    idleLoop();
  }, idleDelay(Math.random()));
})();

/* ---------- live wiring ---------- */
document.addEventListener('monkeybot:vision:start', () => setState('working', 'Scanning…'));
document.addEventListener('monkeybot:routine:pass', () => setState('success'));
document.addEventListener('monkeybot:routine:failed', () =>
  setState('concerned', 'That one failed — retrying with backoff.'));
document.addEventListener('monkeybot:popup:dismissed', () =>
  setState('surprised', 'Popup dismissed!'));
window.addEventListener('message', (event) => {
  if (event.data?.type === 'universe-companion-state') setState(event.data.state);
});

async function poll() {
  if (document.hidden || !settings.enabled || settings.tucked || Date.now() < previewUntil) return;
  let fleet = null, runs = null;
  try {
    const r = await fetch('/api/fleet/status', { cache: 'no-store' });
    if (r.ok) fleet = await r.json();
  } catch { /* offline: idle fallback */ }
  try {
    const r = await fetch('/api/telemetry/runs?limit=5', { cache: 'no-store' });
    if (r.ok) runs = (await r.json()).runs || [];
  } catch { /* telemetry optional */ }
  const mapped = mapStatusToExpression({ fleet, runs, now: Date.now() });
  setState(mapped.state, mapped.line);
}

/* ---------- enable / disable (default OFF) ---------- */
function syncToggles() {
  document.querySelectorAll('[data-companion-toggle]').forEach((btn) => {
    const label = 'Companion Pet: ' + (settings.enabled ? 'On' : 'Off');
    const bold = btn.querySelector('b');
    if (bold) bold.textContent = label; else btn.textContent = label;
    btn.setAttribute('aria-pressed', String(!!settings.enabled));
    btn.title = settings.enabled
      ? 'Turn the companion pet off and remove it from the deck'
      : 'Show the companion pet (it floats over the bottom-right panels)';
  });
}
/* Reflect settings.enabled in the DOM without persisting. When off the
   root is removed entirely: no pet, hover pill, bubble, or controls. */
function reflectEnabled() {
  syncToggles();
  syncSettingControls();
  if (settings.enabled) {
    renderArt();
    renderSkinPicker();
    renderExprButtons();
    if (!root.parentNode) document.body.append(root);
    apply();
    poll();
  } else {
    bubble.hidden = true;
    custom.classList.remove('is-open');
    if (root.parentNode) root.remove();
  }
}
function setEnabled(on) {
  settings.enabled = !!on;
  if (settings.enabled) settings.tucked = false;
  try { localStorage.setItem(KEY, JSON.stringify(settings)); } catch { /* private mode */ }
  reflectEnabled();
}
document.querySelectorAll('[data-companion-toggle]').forEach((btn) => {
  btn.addEventListener('click', () => setEnabled(!settings.enabled));
});
/* Turning the pet off in one window (deck / MultiPlayer) turns it off
   in the other; both share the same localStorage key. */
window.addEventListener('storage', (event) => {
  if (event.key !== KEY) return;
  settings = read();
  if (!SKINS.includes(settings.skin)) settings.skin = SKINS[0];
  reflectEnabled();
});

reflectEnabled();
setInterval(poll, 12000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

window.MonkeyBotCompanion = {
  setState: (s, line) => { previewUntil = Date.now() + 6000; setState(s, line); },
  previewState,
  mapStatusToExpression,
  poke,
  resetPosition,
  show() { setEnabled(true); },
  hide() { setEnabled(false); },
  setEnabled,
  toggle() { setEnabled(!settings.enabled); },
  isEnabled: () => !!settings.enabled,
  getState: () => ({ state, face: state, settings: { ...settings } }),
};
})();
