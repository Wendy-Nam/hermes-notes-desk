---
version: "1.0"
name: "Notes Desk — Editorial Light × Translucent Paper"
palette:
  canvas: "#F7F7F5"
  canvas-sidebar: "#F1F1EE"
  surface: "#FFFFFF"
  surface-glass: "rgba(255, 255, 255, 0.80)"
  surface-tint: "#F2F2EF"
  ink-strong: "#14161D"
  ink: "#262936"
  muted: "#5A6275"
  soft: "#767F94"
  accent: "#E05A2B"
  accent-hover: "#C94A1E"
  accent-tint: "rgba(224, 90, 43, 0.08)"
  link: "#2554A3"
  link-tint: "rgba(37, 84, 163, 0.06)"
  rule: "rgba(20, 22, 29, 0.08)"
  rule-strong: "rgba(20, 22, 29, 0.16)"
typography:
  font-sans: "'Pretendard Variable', Pretendard, -apple-system, BlinkMacSystemFont, 'Apple SD Gothic Neo', sans-serif"
  display-h1:
    size: "clamp(1.65rem, 2.2vw, 2.05rem)"
    weight: 750
    lineHeight: 1.24
    letterSpacing: "-0.03em"
  text-heading:
    size: "20px"
    weight: 700
    lineHeight: 1.38
    letterSpacing: "-0.02em"
  text-body:
    size: "16px"
    weight: 400
    lineHeight: 1.76
  text-sm:
    size: "13px"
    weight: 500
    lineHeight: 1.5
rounded:
  sm: "6px"
  md: "10px"
  lg: "14px"
  xl: "18px"
  full: "9999px"
spacing:
  unit: "8px"
  sidebar-width: "284px"
  topbar-height: "54px"
  paper-max-width: "840px"
  paper-padding: "42px 44px"
components:
  topbar-glass:
    background: "rgba(255, 255, 255, 0.78)"
    backdropFilter: "blur(18px) saturate(140%)"
    borderBottom: "1px solid rgba(20, 22, 29, 0.08)"
  reading-paper:
    background: "#FFFFFF"
    boxShadow: "0 1px 2px rgba(20, 24, 38, 0.04), 0 12px 32px rgba(20, 24, 38, 0.035)"
    border: "1px solid rgba(20, 22, 29, 0.06)"
    rounded: "16px"
  button-primary:
    background: "#E05A2B"
    color: "#FFFFFF"
    height: "34px"
    rounded: "8px"
  tab-underline:
    indicatorHeight: "2px"
    indicatorColor: "#E05A2B"
---

# Notes Desk Design System — Editorial Light × Translucent Paper

## 1. Brand & Style

Notes Desk pairs high-legibility Korean long-form editorial typography with frosted translucent surfaces floating calmly over a quiet warm-neutral stone canvas (`#F7F7F5`). Designed for deep study, lecture review, and transcript reading without visual fatigue.

- **Library and search**: The sidebar shows `전사` for recordings, `자료` for imported materials, and `액션` for tasks. Both lists have one search field with a compact selector labelled `전체`. It filters recordings by category and materials by source format. Passage search and cited Q&A share the floating tutor. A link to a note opens that document directly.
- **Settings**: Open glossary and custom-template controls in a modal so the current note stays in place.
- **Tonal Layering Over Border Cages**: Separate zones through subtle value shifts (`#F1F1EE` sidebar → `#F7F7F5` canvas → `#FFFFFF` paper) rather than heavy nested borders.
- **Frosted Controls**: Sticky viewbars, audio transport, context popovers, dropdown menus, and modals use `rgba(255, 255, 255, 0.80)` with `backdrop-filter: blur(18px) saturate(140%)`.

## 2. Typography Discipline

- **Single Versatile Variable Family**: `Pretendard Variable` across all weights (`400`–`750`), with `font-variant-numeric: tabular-nums` on timestamps (`[MM:SS]`), durations, and RAG match scores.
- **Strict 3-Step Body Scale**: `20px` headings (`h2`), `16px` long-form prose and dialogue, `13px` controls and metadata. Differentiate `h3`, buttons, and labels via weight and ink tone rather than inventing extra intermediate sizes.
- **Architectural Headline**: The document `<h1>` scales cleanly (`clamp(1.65rem, 2.2vw, 2.05rem)`) with tight `-0.03em` tracking directly inside the reading sheet.

## 3. Restraint Rules

- **Zero Emoji Noise in UI Chrome**: All navigation tabs, toolbar buttons, category filters, and action triggers use crisp `16px` monochrome stroke SVG icons.
- **Reading controls**: Keep view tabs, source comparison and document tools near the note. Place a round chat launcher at least 56px wide in the lower-right corner. Chat offers questions about the current note or the library.
- **Plain Typographic Metadata**: Document cards and list items use plain middot-separated metadata (`코칭 · 12-01 · 37분`) without decorative colored capsule tags.

## 4. Motion & Accessibility

- Interactive transitions use `180ms cubic-bezier(0.22, 1, 0.36, 1)` on `transform`, `opacity`, and `background-color` only, and respect `@media (prefers-reduced-motion: reduce)`.
- Use a centered 840px reading sheet when space permits. Shrink it for small screens and source comparison. Opening chat overlays the page, so the reading width stays steady. Use `word-break: keep-all` for Korean text.

## Meeting connector icons

The meeting and recording cards use the providers’ product icons, stored locally in `assets/meeting-apps.png`. Each icon identifies its respective integration. The original assets are published by [Tiro](https://tiro.ooo/images/tiro-app-icon.png), [Callabo](https://callabo.ai/favicons/callabo_favicon_production_120.png), [Readray](https://readray.ai/landing/readray/readray-favicon.svg), [PLAUD](https://www.plaud.ai/cdn/shop/files/plaud-fa.png), and [Google Meet](https://www.gstatic.com/images/branding/productlogos/meet_2026/v2/web/192px.svg).
