---
name: change-portal-theme
description: Change the visual theme of the agent web portal (FastHTML) on user demand — colors, fonts, border radius, dark/light palette, and full re-skins. Use whenever the user asks to restyle the portal, switch between dark/light, apply a named palette (Dracula, Nord, Solarized, GitHub, ...), tweak primary/background/text colors, change fonts, or align the portal to a brand. Triggers: "change the portal theme", "make the portal dark/light", "use the X theme", "change colors", "change font", "make it look like Y", "rebrand the portal".
---

# Change the portal theme

The portal's whole look is driven by CSS design tokens. Every component in `app/ui.py` and every tab
reads colours, fonts and radii from these variables, so a theme change is a token edit — never a
per-component change.

## Where to edit

**Primary file:** `app/static/style.css` — only the `:root { ... }` block at the top.

| Token group | Variables |
|-------------|-----------|
| Surfaces | `--bg`, `--bg-elev`, `--surface`, `--surface-2`, `--surface-3`, `--border`, `--border-strong` |
| Text | `--text`, `--text-2`, `--muted`, `--faint`, `--link` |
| Brand | `--primary`, `--primary-strong`, `--primary-ink` (text on primary), `--primary-soft` |
| Status | `--info`, `--success`, `--warning`, `--danger`, `--accent` (+ their `*-soft` translucent variants) |
| Shape / type | `--radius-sm`, `--radius`, `--radius-lg`, `--shadow`, `--font`, `--mono` |

Leave the layout tokens (`--sidebar-w`, `--drawer-w`, `--topbar-h`) and everything below `:root` alone.
Never hard-code hex colours in `app/*.py` (see `.claude/rules/portal-app.md`).

**Fonts:** if you change `--font` / `--mono` to a web font, also update the Google Fonts `Link` in the
`hdrs` tuple of `app/main.py` so the font is actually loaded.

**Emoji / title:** `PORTAL_ICON` and `PORTAL_TITLE` in `app/main.py`.

## Decision flow

1. **Palette named** ("use Dracula", "make it Nord-like") → set the surface/text/brand/status tokens
   from that palette's published colours.
2. **Dark / light flip** → rewrite the surface and text tokens (light: light `--bg`/`--surface*`,
   dark `--text*`); keep enough contrast for `--muted` text; re-derive the `*-soft` variants
   (same hue, ~0.14 alpha).
3. **Specific tweak** (brand colour, font, radius) → edit only the matching tokens.
4. **Ambiguous request** ("make it nicer") → propose 2–3 palettes to the user before editing.

## Applying the change

1. Edit the `:root` block in `app/static/style.css`.
2. Static files are served fresh on each request — tell the user to hard-reload the browser tab.
3. Run `uv run python scripts/app_check.py` if you also touched `app/main.py`.
4. `git add app/static/style.css` (and `app/main.py` if changed).

## Checklist before declaring done

- [ ] Only `:root` tokens changed in `app/static/style.css` (plus the font `Link` in `app/main.py` if the font changed).
- [ ] Text remains readable on every surface (check `--muted` on `--surface`).
- [ ] `*-soft` variants updated to match their base colours.
- [ ] User told to reload the browser tab.
