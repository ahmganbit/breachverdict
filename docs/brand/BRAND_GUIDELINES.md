# BreachVerdict Brand Guidelines

## Position

**BreachVerdict** is vendor risk intelligence for healthcare teams. The voice is
calm, precise, and evidence-led: we turn public HHS breach reports into a
defensible screening workflow, not a legal verdict or compliance certificate.

Tagline: **Vendor Risk Intelligence**

One-line description: *HHS breach-history screening for healthcare vendor due
diligence.*

## Logo system

The mark is a luminous hexagonal shield/verdict badge: cyan → blue → violet →
pink gradient around a dark center, with a white check for a completed review
and an amber beacon for the signal in the data.

| Asset | Use |
|---|---|
| [`static/logo.svg`](../../static/logo.svg) | Horizontal lockup on dark backgrounds |
| [`static/logo-mark.svg`](../../static/logo-mark.svg) | Mark alone; scalable web/UI use |
| [`static/favicon.svg`](../../static/favicon.svg) | Browser favicon |
| [`static/logo-mark.png`](../../static/logo-mark.png) | Raster mark for PDFs and documents |
| [`static/apple-touch-icon.png`](../../static/apple-touch-icon.png) | Mobile home-screen icon |
| [`static/og-image.png`](../../static/og-image.png) | 1200×630 social/AI link preview |
| [`docs/brand/breachverdict-banner.png`](breachverdict-banner.png) | README and document banner |
| [`docs/brand/logo-lockup.png`](logo-lockup.png) | Transparent lockup for dark slide/doc backgrounds |

Do not stretch, recolor, outline, or place the mark on a low-contrast photo. Keep
clear space around the mark equal to at least half the mark's width. The amber
beacon should remain visible at normal UI sizes.

## Color system

| Token | Hex | Purpose |
|---|---|---|
| Night | `#060A18` | Primary background |
| Panel | `rgba(12, 21, 43, 0.72)` | Glass panels |
| Ink | `#F8FAFF` | Primary text |
| Muted | `#9AA9C4` | Secondary text |
| Cyan | `#22D3EE` | Primary accent, links, focus |
| Electric Blue | `#60A5FA` | Gradient midpoint |
| Violet | `#8B5CF6` | Primary brand depth |
| Signal Pink | `#EC4899` | Gradient endpoint and critical energy |
| Beacon Amber | `#FBBF24` | Logo beacon and attention details |
| Verified Green | `#34D399` | Low-risk/success |

Signature gradient:

`linear-gradient(115deg, #22D3EE 0%, #60A5FA 28%, #8B5CF6 62%, #EC4899 100%)`

Risk colors: critical `#FB7185`, high `#FB923C`, medium `#FACC15`, low
`#34D399`. Use color plus label/icon; never rely on color alone.

## Typography

- Display and UI: **Inter** with **Segoe UI** / system-ui fallback.
- Data/mono details: **JetBrains Mono** / Cascadia Code / Consolas fallback.
- Headlines are tight and confident (`letter-spacing: -0.03em`), body text is
  readable and restrained, labels are uppercase with wide tracking.
- Avoid loading remote fonts. The brand works with installed system fallbacks.

## Interface style

**Aurora glass:** a dark midnight atmosphere with soft cyan/violet/pink light,
subtle 72px grid, translucent panels, thin luminous gradient borders, and
bright gradient primary actions. Use plenty of negative space, crisp cards, and
compact data chips. Futuristic does not mean unreadable: body copy stays
high-contrast and the interface stays fast and accessible.

## Voice

- Lead with the buyer's job: *screen a vendor before you sign*.
- Be precise about evidence: *matching HHS OCR reports*, not "proven breach."
- Always pair risk scores with context and limitations.
- Never claim "HIPAA compliant," "official," or "guaranteed." The product is a
  screening aid and does not provide legal advice.
- Prefer plain-language verbs over AI buzzwords. The brand is intelligence, not
  a chatbot.

## Assets can be regenerated

Raster assets are generated with Pillow:

```powershell
python scripts/generate_brand_assets.py
```

SVG marks and the shared web theme live in `static/`. The web UI loads
`static/brand.css`; metadata and PDFs receive the brand through
`BRAND_NAME=BreachVerdict`.
