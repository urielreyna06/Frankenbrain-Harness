---
name: web-ui-review
description: >
  Use when designing, refining, or reviewing web UI/UX surfaces (React, CSS,
  Tailwind, forms, onboarding, themes, printable PDFs) to enforce surface-mode
  discipline, measurable WCAG/overflow audits, Nielsen cognitive checks, and
  Playwright visual Check 0 evidence before closing frontend work.
do_not_trigger:
  - "pure backend logic, SQL migrations, or REST API routing without UI changes"
  - "Python unit tests, CLI scripts, or vault metadata audits"
  - "observability queries (DQL/KQL), Terraform drift, or security pentests"
  - "technical architecture diagrams in Mermaid or SVG"
tags: [skill, ui-ux, frontend, accessibility, web-review]
metadata:
  version: "1.1.0"
  sources: "2026-11-29-harvest-impeccable-taste-skill.md; 2026-11-29-harvest-web-uiux-chrome-pro-max.md; 2026-12-19_rumbo-cierre-semestral-y-learnings.md"
---

# Web UI Review (FBK)

Compact, evidence-first UI/UX contract synthesized from FBK frontend harvests (`impeccable`, `taste-skill`, `modern-web-guidance-src`, `ui-ux-pro-max-skill`) and live Rumbo product reviews. Zero external code or static style CSVs.

## 1. Declare Surface Mode Before Editing

Classify the specific view (not the whole product) before designing or auditing:

- **Persuade** (landing, marketing): clear value proposition, strong hierarchy, focused CTA.
- **Operate** (onboarding, forms, dashboards, kanban, settings): scanability, consistent controls, zero decorative clutter, immediate feedback.
- **Read** (docs, printable CV/PDF, reports): typography, spacing, print pagination, zero visual noise.
- **Experience** (portfolios, showcases): expressive layout without sacrificing legibility.

Never apply landing-page theatrics to `Operate` screens.

## 2. Single Source of Design Truth (`MASTER.md` + Tokens) & Brand Personality

- Maintain one project-level design contract (`design/MASTER.md` or equivalent) and shared CSS custom properties (`:root` / `.dark`) for surface colors, borders, text hierarchy, controls, scrollbars, and transitions.
- Never overwrite an existing `MASTER.md` silently; update incrementally.
- Light mode must use soft off-white/muted surfaces (avoid glaring `#FFFFFF` full-bleed canvases) while keeping WCAG AA contrast (`>= 4.5:1` text, `>= 3:1` UI controls).
- **Anti-"plain" brand continuity:** never leave Auth, Landing, or empty states feeling flat or disconnected from the product's visual identity. Carry subtle canvas depth, consistent brand art/motifs, and clear visual hierarchy across every surface.

## 3. Separate Measurable `audit` from Cognitive `critique`

### A. Technical `audit` (blocking on P0/P1)
- **Contrast & Theming:** verify both light and dark modes (`>= 4.5:1` text, `>= 3:1` non-text borders/controls).
- **Controls Consistency:** zero unstyled native browser checkboxes, radios, or jarring white scrollbars clashing with the active theme; keyboard accessible (`:focus-visible`, `role="switch"` / `aria-checked`).
- **Overflow & Responsive:** zero unintended horizontal scrollbars at desktop (`1280px`) and mobile (`375px`); third-party auth/embed widgets (e.g., Clerk) must fit cleanly inside their card containers without clipping.
- **Whole-App Motion & Affordance (audit in one pass, never piecemeal):**
  - Smooth anchor scrolling (`scroll-behavior: smooth` + `scroll-margin-top`) and `viewTransition` crossfade on route links.
  - Zero abrupt native `<details>` disclosures or snapping modals/drawers: use animated `grid-rows` accordions with rotating chevrons, backdrop fade + subtle blur, and panel scale/slide transitions.
  - Tactile hover/press affordance on every clickable navigation element—including brand logos linking back to `/` or home (`hover:-translate-y-[1px]`, soft shadow/tint, subtle icon motion, `active:scale-[0.98]`).
  - Respect `@media (prefers-reduced-motion: reduce)` globally (including `scroll-behavior: auto`).
- **Branded Loading & States:** every async action, auth check, upload, and post-onboarding handoff has explicit `idle`, branded animated `loading/progress` (e.g., animated SVG brand mark instead of cold gray skeletons on full transitions), `empty`, and actionable `error` states.
- **External / Scraped Content Ergonomics:** paginate long lists (e.g., 10 items/page with `Anterior / 1 2 3… / Siguiente` + count) and parse raw external/scraped descriptions into XSS-safe structured React blocks (headings, bullet lists, bold spans, split long paragraphs)—never render raw escaped markdown walls.
- **Deterministic UI Gate:** back prose rules with a repo-local automated test (e.g., `uiQuality.test.ts`) that fails CI on unstyled native checkboxes, interactive buttons missing `hover:`/`transition` feedback, or banned technical/brand leaks.

### B. Cognitive `critique` (Nielsen + Copy Lint)
- **Zero Technical Leaks in UI Copy:** never show raw schema keys (`contact.location`, `summary`), template tokens (`{{...}}`), wrong app names, or untranslated strings in user-facing surfaces. Pair every banned pattern with a concrete human-friendly Spanish/target-language replacement.
- **Form Guidance:** every non-obvious input has an intuitive label, realistic shaded `placeholder` example, and format hint.
- **Guided Transitions:** never jump abruptly across views after a major action (e.g., CV upload or onboarding completion) without confirming what happened and transitioning smoothly to the next high-value step.

## 4. Check 0 (Evidence) & Closed Verdict

Before marking any UI task or PR done:

1. **Check 0:** capture real rendered Playwright screenshots (light + dark mode, desktop viewport) of the changed views—including production Docker/Nginx builds when auth or build-time env flags are involved. Agent narration alone is never evidence.
2. **Fail -> Pass calibration:** confirm the Playwright/unit check reproduces the prior gap or verifies the new behavior deterministically.
3. **Closed Verdict:** the independent reviewer outputs one of:
   - `recapture` (missing/broken screenshots or unverified state)
   - `fix` (P0/P1 audit or cognitive defect found)
   - `ship` (all measurable checks and visual evidence pass)
