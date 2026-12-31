# Domain, Hosting, and AI-Search Launch Path

This is the recommended path from a working local app to a live paid product.
It is intentionally iterative: finish one gate, then move to the next.

## Decisions

| Decision | Recommended choice | Why |
|---|---|---|
| Domain | **BreachVerdict.com** | Unique, brandable, alliterative, clear to a compliance buyer, and available when checked |
| Hosting | **Render Starter** (`0.5c-512mb`) | Always-on Flask runtime with predictable $7/month tier, native Python, managed TLS, custom domains, health checks, and the included `render.yaml` |
| Database | **Neon Free PostgreSQL** | Permanent free tier as of December 2026, enough storage/compute for license records, no credit card, works with the app's `DATABASE_URL` backend |
| DNS | **Cloudflare DNS** | Free DNS, registrar at cost, easy CNAME/TXT records for Render and Search Console |
| Email | **Resend** (recommended) | Branded welcome/cancel messages and emailed license keys; without it the key is shown only on the purchase success page |

Estimated fixed cost before traffic: **~$7/month for Render Starter** plus
**~$10–15/year for the domain**. Neon Free has no fixed monthly requirement on
the free plan used here; Flutterwave charges transaction fees on payments.
Domain/registrar prices vary by
promotion, renewal date, and taxes.

## 1. Domain choice

### Primary: BreachVerdict.com

Why this name:

- It is short (13 characters), pronounceable, and easy to recall.
- It describes the outcome a buyer wants: a defensible vendor screening verdict.
- It avoids putting “HIPAA” in the domain, which can imply official government
  affiliation or a compliance certification.
- It is broad enough to grow beyond one HHS snapshot while still sounding
  healthcare/risk-specific.
- It gives AI systems a distinct entity name to associate with the product,
  instead of competing with thousands of generic “HIPAA compliance” pages.

Availability checked on **30 December 2026**: Verisign RDAP returned no
registration record for `breachverdict.com` and public DNS returned no A/NS
records. Availability can change at any moment. Buy through a registrar and
confirm the price before paying.

### Alternatives if BreachVerdict.com is taken by purchase time

These were also unresolvable/unregistered in the same check, in priority order:

1. **BreachFathom.com** — unique and brandable, but less immediately clear and
   shares the “Fathom” name with brands in other markets.
2. **ClinicVendorCheck.com** — clearest description, but long, generic, and
   weaker as a long-term brand.
3. **BreachDossier.com** — professional; slightly long and suggests a report
   rather than a scanner.
4. **VendorCipher.com** — abstract and security-adjacent; less obvious to a
   clinic buyer.
5. **VendorLighthouse.com** — descriptive but long and likely to blend into
   other “lighthouse” security brands.

Not available at the check: `vendorverdict.com`, `vendortriage.com`,
`vendordossier.com`, `vendorlens.com`, `breachlens.com`, `breachscope.com`,
`vendorscope.com`, `breachatlas.com`, `vendorbeacon.com`, `vendorsignal.com`,
`vendorwatch.com`, `breachwatch.com`, and many other obvious combinations.

### Before you buy

- Do a basic trademark search in your selling jurisdictions (for example USPTO
  in the US) and ask a qualified adviser if you plan to invest heavily in the
  brand. The domain check is not trademark clearance.
- Prefer `.com`. Avoid adding “AI” just because it is fashionable; the product
  is a data and workflow tool, and “AI” in a domain ages badly.
- Buy only the primary `.com` at first. Do not spend money on defensive TLDs
  before the first customer.

Recommended registrar: **Cloudflare Registrar** (at-cost renewals) or
**Porkbun** (simple UI). Turn on auto-renew and WHOIS privacy.

After purchase, point nameservers to Cloudflare if the registrar is not
Cloudflare. You will add DNS records in step 4.

## 2. Why Render Starter + Neon Free

### Hosting comparison for this specific app

| Option | Monthly starting cost | Fit for this app |
|---|---|---|
| **Render Starter** | **$7** | Best balance: always-on, native Python, managed TLS/custom domain, health checks, straightforward GitHub deploy, existing `render.yaml` |
| Railway Hobby | $5 minimum usage | Good alternative; always-on and usage-based. Fine if you want one-click Postgres and do not mind variable metered bills |
| Render Free | $0 | Sleeps on idle; fine for private validation, bad for cold outreach or paying clinics |
| Fly.io | Usage-based | More infrastructure control; not the simplest path to a first customer |
| Hetzner VPS | ~€4–5 | Cheapest raw server, but you own Linux updates, TLS, backups, and firewalls |
| Vercel / Cloudflare Workers | Free/low | Serverless model is a poor fit for this app's long-running background refresh, threads, and file-based PDF flow |
| PythonAnywhere | Low/free limited | Flask-friendly but more restrictive for the full app and scaling; not needed |

The app's `render.yaml` is set to the Starter plan so you do not accidentally
send a paying visitor to a sleeping free instance. Change `plan: starter` to
`plan: free` only if you deliberately want a zero-cost test environment.

### Why Neon Free instead of a database on the same host

- Current Neon Free includes 1 GB storage, 100 CU-hours per project/month, and
  5 GB egress per project at $0, with scale-to-zero after inactivity.
- License records are tiny. The database can wake when a login/webhook needs it.
- It is external to Render, so a Render redeploy does not erase subscription
  state.
- The app already selects PostgreSQL when `DATABASE_URL` is set and reports the
  backend at `/healthz`.

Use the same region for Render and Neon when possible. For a US-facing product,
choose **Ohio** (US East) or **Oregon** (US West) based on where you expect most
users. Do not obsess over this before a customer; just keep both services in the
same country/region.

## 3. Create the accounts and first deployment

You need to do these with your own accounts and payment method:

1. Create a GitHub repository for the project (for example
   `breachverdict`). Push the contents of this package folder so
   `app.py` and `render.yaml` are at the repository root.
2. Create a **Neon** project. Copy the connection string (pooled is fine) and
   make sure it includes `sslmode=require`.
3. Create a **Render** account and connect GitHub. Create a Blueprint/Web
   Service from the repo. `render.yaml` supplies the build/start commands and
   the Starter plan.
4. At Blueprint creation, Render prompts only for `DATABASE_URL`; paste the
   Neon connection string. The Blueprint generates `SECRET_KEY`, sets
   `SITE_URL=https://breachverdict.com`, `BRAND_NAME=BreachVerdict`,
   `TRUST_PROXY=1`, and the refresh/preview defaults.
5. After the first healthy deploy, add these in the Render Dashboard:
   - Flutterwave variables (`FLUTTERWAVE_SECRET_KEY`, `FLUTTERWAVE_PAYMENT_PLAN_ID`, `FLUTTERWAVE_WEBHOOK_SECRET`, `FLUTTERWAVE_CURRENCY`, `FLUTTERWAVE_AMOUNT`, `BILLING_PROVIDER=flutterwave`)
   - `SUPPORT_EMAIL`, `LEGAL_ENTITY_NAME`
   - optional `RESEND_API_KEY`, `FROM_EMAIL`
6. Deploy and open the generated `onrender.com` URL. Check
   `/healthz` before adding the custom domain. It must show PostgreSQL,
   `durable: true`, `ok: true`, and a current HHS snapshot.
7. Run `https://YOUR-SERVICE.onrender.com/sample-report.pdf` and a free preview
   on Anthem.

If you cannot run `python app.py preflight` locally with your production
variables, use Render's shell or set them in a temporary local PowerShell
session and rerun preflight there. Do not paste secrets into chat or commit them.

## 4. Connect the domain

Render's current custom-domain guide (for Cloudflare DNS):

1. In Render: **Service → Settings → Custom Domains → Add Custom Domain**.
   Add `breachverdict.com`. Render automatically adds/redirects `www` when you
   add the root domain (and vice versa).
2. In Cloudflare **DNS → Records**, remove any existing `AAAA` records for the
   domain. Render uses IPv4 and their docs warn that `AAAA` records can interfere.
3. Create two **CNAME** records pointing to the Render service's
   `onrender.com` hostname:
   - Name `@` → your service hostname
   - Name `www` → your service hostname
   Set both to **DNS only** (gray cloud) while Render verifies ownership and
   issues the certificate.
4. In Cloudflare **SSL/TLS → Overview**, set encryption to **Full**.
5. In Render's Custom Domains panel, click **Verify**. Wait for TLS issuance.
6. After the certificate is valid, you may optionally turn the Cloudflare
   proxy on (orange cloud). If you do, test preview, login, PDF download,
   webhooks, and `/healthz` again before trusting it.
7. In Render, optionally disable the `onrender.com` subdomain once the custom
   domain works, so search engines and AI systems see one canonical host. The app
   already emits canonicals using `SITE_URL`.

After DNS is live, confirm:

- `https://breachverdict.com/` loads.
- `https://www.breachverdict.com/` redirects to the root domain (or the reverse,
  consistently).
- `https://breachverdict.com/robots.txt` lists the sitemap.
- `https://breachverdict.com/sitemap.xml` returns public URLs on the custom
  domain.
- `https://breachverdict.com/llms.txt` returns the product summary.
- View source on `/` and confirm canonical, `og:title`, JSON-LD, and the FAQ are
  present.
- `/healthz` still reports `SITE_URL`-based output and PostgreSQL healthy.

## 5. AI-search and traditional SEO setup

What is already implemented in the app:

- Server-rendered landing content, FAQ, sample report, preview, and legal pages.
- Canonical URLs and meta descriptions; `og:` and Twitter card metadata.
- JSON-LD `Organization`, `WebSite`, `SoftwareApplication`, `Offer`, and
  `FAQPage` structured data matching visible page content.
- `robots.txt` that allows public content and blocks private scan/download/auth
  endpoints.
- `sitemap.xml` with the public pages and sample PDF.
- `llms.txt` product summary and key-page links.

What you must do after the domain is live:

1. **Google Search Console** — add the domain property, verify via a Cloudflare
   DNS TXT record, and submit `https://breachverdict.com/sitemap.xml`.
2. **Bing Webmaster Tools** — add/import the site and submit the sitemap.
3. **Rich Results Test** — test the home page for `SoftwareApplication` and
   `FAQPage`; fix any errors it reports.
4. **Manual AI visibility baseline** — once per week, ask ChatGPT, Perplexity, and
   Google (AI Overviews/AI Mode where available) queries such as:
   - “check if a healthcare vendor had an HHS breach”
   - “HIPAA vendor risk scanner”
   - “how to check a vendor against the HHS breach portal”
   Record whether the brand is mentioned/cited and which competitors appear.
5. **Entity consistency** — use the same brand name, description, and URL on your
  LinkedIn company page/founder profile, GitHub README, social bios, Flutterwave
   product page, and directory listings. That helps search and AI systems
   associate the entity with the domain.
6. **Publish original, useful pages on the same domain** (after launch):
   - “HHS OCR breach portal: what the public data includes and what it misses”
   - “Healthcare vendor due-diligence checklist for small clinics”
   - “How to verify a vendor’s HHS breach history”
   - a quarterly, first-party data note from your snapshot
   Use real answers, dates, sources, author/entity information, and internal links.
   Do not mass-generate thin vendor pages or fake reviews.
7. **Earn mentions** — answer real questions in healthcare IT/compliance
   communities and link to the free preview or the relevant guide. AI answers
   tend to cite pages that are crawlable, specific, and referenced elsewhere.

### What Google itself says

Google's 2026 guidance for generative AI features says the foundations are still
SEO: helpful original content, crawlability, and normal technical hygiene. It
does **not** require special AI-only schema or an `llms.txt` file for Google
Search, and `llms.txt` does not hurt or help Google rankings. Keep `llms.txt`
for assistants that choose to read it, but treat it as a bonus, not a strategy.
Structured data remains useful for eligibility for rich results.

### What not to do

- Do not hide text, generate doorway pages for every vendor, or fake ratings.
- Do not block AI search crawlers if you want to be cited; private routes are
  already blocked.
- Do not put the app on a free sleeping host for paid outreach.
- Do not launch paid ads before one stranger has paid and stayed active.

## 6. Iteration gates

### Gate A — Domain

- [ ] Buy `BreachVerdict.com` (or chosen alternative), auto-renew on.
- [ ] Nameservers at Cloudflare.
- [ ] Confirm no `AAAA` records.

### Gate B — Accounts and deployment

- [ ] Push repository to GitHub.
- [ ] Neon project created; `DATABASE_URL` stored securely.
- [ ] Render Starter service created from `render.yaml`.
- [ ] Environment variables set; `BRAND_NAME=BreachVerdict`, `SITE_URL` set.
- [ ] `/healthz` shows PostgreSQL durable/ok.

### Gate C — DNS and trust

- [ ] Render custom domain added.
- [ ] Cloudflare `@` and `www` CNAMEs point to Render, DNS-only for verification.
- [ ] Render domain verified; TLS valid.
- [ ] `BRAND_NAME` appears on page title, dashboard, and PDFs.
- [ ] Policy pages show real `LEGAL_ENTITY_NAME` and `SUPPORT_EMAIL`.

### Gate D — Payment

- [ ] Flutterwave webhook set to `https://breachverdict.com/flutterwave-webhook` with a secret hash.
- [ ] Real purchase → activation → full scan → PDF → cancel → revival tested.

### Gate E — Search and AI discovery

- [ ] Search Console and Bing Webmaster Tools verified.
- [ ] Sitemap submitted.
- [ ] Rich Results Test shows no blocking errors.
- [ ] Weekly AI visibility baseline started.
- [ ] First 10 prospect messages sent with the free-preview URL.
