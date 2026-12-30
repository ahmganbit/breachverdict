# Launch Readiness — Owner Actions

The software is built and tested. This file is the short list that only you can
finish: accounts, real payment credentials, legal review, deployment, and
outreach.

**Do not start with ads or another feature.** The next milestone is one real
card payment followed by one cancelled subscription that correctly loses access.

## 0. Make three business decisions

1. **Legal entity name** — set `LEGAL_ENTITY_NAME` to your real legal entity.
2. **Support email** — use a monitored address on a domain you control, not a
   free placeholder. Set `SUPPORT_EMAIL`.
3. **Refund policy** — the app and launch kit now state a 14-day first-month
   refund guarantee. Confirm you can honor it, or edit the policy before launch.

## 1. Create the accounts and collect the secrets

| Service | What to create | Value to keep |
|---|---|---|
| Payhip | $79/month subscription product; enable license keys | Checkout URL, product link/key, product secret key, developer API key |
| PostgreSQL | Neon, Supabase, or Render PostgreSQL | `DATABASE_URL` including `sslmode=require` |
| Hosting | Render Starter ($7/mo) recommended, or Railway Hobby ($5 minimum usage) | Deployed URL |
| Domain/email | Domain and a monitored support mailbox | Public app URL and `SUPPORT_EMAIL` |
| Resend (optional but recommended) | Verified sender/domain | `RESEND_API_KEY`, `FROM_EMAIL` |

Payhip setup:

1. Product type: subscription, $79/month.
2. Enable license keys so Payhip emails each buyer a key.
3. Set the Payhip webhook URL to `https://YOUR-APP/payhip-webhook`.
4. Enable **paid**, **refunded**, **subscription.created**, and
   **subscription.deleted**.
5. Copy the product secret and the developer API key into the app environment.

## 2. Configure hosting environment variables

Do not put secrets in Git. Enter them in the Render/Railway dashboard or a local
untracked shell for a final test.

Generate a session secret with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Required for a real launch:

| Variable | Notes |
|---|---|
| `SECRET_KEY` | Long random value; changing it logs everyone out |
| `DATABASE_URL` | PostgreSQL connection string; do not leave this on the JSON fallback in production |
| `PAYHIP_CHECKOUT_URL` | Public $79/month product URL |
| `PAYHIP_PRODUCT_SECRET_KEY` | Enables live license activation |
| `PAYHIP_PRODUCT_LINK` | Product key; recommended to prevent cross-product activation |
| `PAYHIP_API_KEY` | Verifies Payhip webhook signatures |
| `SUPPORT_EMAIL` | Shown on landing, legal pages, and support links |
| `LEGAL_ENTITY_NAME` | Your legal entity on policy pages |
| `COOKIE_SECURE=1` | Required once the app is served over HTTPS |
| `SITE_URL` | Canonical HTTPS domain (e.g. `https://breachverdict.com`) |
| `BRAND_NAME` | Public brand name (e.g. `BreachVerdict`) |
| `TRUST_PROXY=1` | Required on Render/Railway so canonical URLs use the public HTTPS host |

Recommended:

| Variable | Notes |
|---|---|
| `RESEND_API_KEY` and `FROM_EMAIL` | Sends welcome/cancellation email; without these, app emails are simulated and logged |
| `HHS_AUTO_REFRESH_DAYS=30` | Keeps HHS data fresh automatically |
| `HHS_REFRESH_RETRY_MINUTES=60` | Backoff after a failed refresh |

## 3. Run preflight, then deploy

Set the production variables in your shell (or a temporary local environment)
and run:

```powershell
python app.py preflight
python -m unittest discover -s tests -v
```

`preflight` must show **zero `FAIL` items**. Address every `WARN` you can. Then
deploy and check:

```text
GET https://YOUR-APP/healthz
```

Expected shape:

```json
{
  "status": "ok",
  "data": {
    "reports_total": 8203,
    "auto_refresh": {"enabled": true, "stale": false, "in_progress": false},
    "licenses": {"backend": "postgres", "durable": true, "ok": true}
  }
}
```

If `licenses.backend` is `json`, `DATABASE_URL` is missing or the app has not
restarted with it. Do not take payment until it reports `postgres` and
`durable: true`.

## 4. Complete one real payment test

Use your own card and do not skip this:

- [ ] Buy the Payhip product with a real card.
- [ ] Confirm Payhip's license-key email arrives.
- [ ] Activate at `https://YOUR-APP` with the purchase email + key.
- [ ] Run a free preview on `Anthem` before signing in; see the headline result.
- [ ] Sign in and run a full `Anthem` scan; see the named entities and report.
- [ ] Download the PDF and open both pages.
- [ ] Cancel from Payhip and confirm the `subscription.deleted` webhook revokes
      access. Wait for Payhip's delivery, then reload `/scan` or the app.
- [ ] Resubscribe. Confirm a new payment event/new key restores access. Do not
      reuse a cancelled key as your reactivation test; the app blocks that on
      purpose.
- [ ] Check `/healthz` again after each step.
- [ ] Follow `09_DOMAIN_HOSTING_SEO.md` for domain/DNS and the free/paid hosting choice.

If the webhook does not arrive, check the Payhip webhook URL, the selected
events, and `PAYHIP_API_KEY`. The endpoint must return HTTP 200. Payhip retries
non-200 responses for up to three hours.

## 5. Complete legal and trust review

- [ ] Review `/privacy`, `/terms`, and `/refund-policy` with a qualified adviser
      for your entity and jurisdiction.
- [ ] Set `LEGAL_ENTITY_NAME` to your real legal entity. The default is a
      generic description, not a substitute for a legal name.
- [ ] Confirm the provider list (Payhip, host, PostgreSQL provider, Resend)
      matches what you actually deploy.
- [ ] Link Payhip checkout to your terms/refund policy if Payhip requires it.
- [ ] Confirm the 14-day first-month refund process is something you can
      actually administer.
- [ ] Keep patient data out: the tool is for vendor/organization names only.

The policies are baseline drafts, not legal advice. Do not claim “HIPAA
compliant” anywhere; the product is a screening aid.

## 6. Prepare the domain and delivery

- [ ] Point a custom domain at the deployed app; do not send paid traffic to a
      raw Render URL.
- [ ] Verify the domain in Resend and add SPF/DKIM as directed, or leave email
      simulated and let Payhip handle license-key email.
- [ ] Before outreach, use an always-on instance or warm the app; Render's free
      tier sleeps and a 30–60 second first load hurts trust.
- [ ] Open the site on a phone and run one preview and one activation/login.

## 7. Get the first customer

The free preview and sample PDF are now the opening move:

1. Pick one niche: dental, therapy, chiropractic clinics, or an IT/MSP serving
   small practices.
2. Build a list of **30–50 real prospects** from public business directories.
   Do not collect patient information or use private data.
3. Send 10 personalized messages per day. Lead with a free preview for a vendor
   they likely use, not a generic “AI compliance” pitch.
4. Ask one question: *“Would this save you time on your annual vendor review?”*
5. Offer a short call or a first-month paid pilot. Use the 14-day guarantee to
   remove risk.
6. Track replies in `07_METRICS_TRACKER.csv` and iterate on the message, not on
   another feature.

Useful opening line:

> I built a free HHS vendor breach preview. You can check one of your vendors
> here: [YOUR-APP URL]. The full report is $79/month if it is useful. Would you
> be open to telling me whether this is something your practice would use?

Success for the first week is **10 real conversations**, not 1,000 anonymous
visitors. Do not spend on ads until a stranger has paid and stayed active.

## 8. Go/no-go gate

- [ ] `python app.py preflight` has zero failures.
- [ ] Tests pass from the deployed commit.
- [ ] `/healthz` reports PostgreSQL durable and `ok: true`.
- [ ] Real purchase, activation, scan, PDF, cancellation, and reactivation tested.
- [ ] Legal pages reviewed and entity/support email set.
- [ ] Landing page has a working checkout URL and free preview.
- [ ] One niche chosen and first 10 prospects contacted.
