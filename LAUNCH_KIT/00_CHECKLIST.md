# Launch Checklist — BreachVerdict

## Phase 1: Build (Week 1-2)
- [ ] Run `python -m unittest discover -s tests -v` and confirm all tests pass
- [ ] Work through `08_LAUNCH_READINESS.md` and run `python app.py preflight` with production variables
- [ ] Follow `09_DOMAIN_HOSTING_SEO.md` for the domain, Render Starter + Neon, Cloudflare DNS, and search-console setup
- [ ] Refresh the HHS snapshot with `python breach_data.py --refresh`
- [ ] Push code to GitHub
- [ ] Create a Neon/Supabase PostgreSQL database and copy its `DATABASE_URL`
- [ ] Set all secrets, `DATABASE_URL`, and Flutterwave variables in the Render dashboard
- [ ] Deploy to Render Starter (always-on) for production; use free only for a private test
- [ ] Visit `/healthz` — confirm `status: ok`, expected HHS snapshot counts, and `licenses.durable: true`
- [ ] Visit `/test-scraper` — confirm Anthem is found and FakeVendor123 is not
- [ ] Run 5 test vendor scans, download PDFs, check formatting
- [ ] Run the public free preview and open the sample report from the landing page
- [ ] Have privacy, terms, and refund pages reviewed; set `LEGAL_ENTITY_NAME` and `SUPPORT_EMAIL`
- [ ] Set `SUPPORT_EMAIL` and `LEGAL_ENTITY_NAME`

## Phase 2: Payments (Day 1, ~1 hour)
- [ ] In Flutterwave, copy the API secret key into `FLUTTERWAVE_SECRET_KEY`
- [ ] Set `FLUTTERWAVE_CURRENCY=USD` and `FLUTTERWAVE_AMOUNT=79`
- [ ] Run `python app.py create-flutterwave-plan` and set `FLUTTERWAVE_PAYMENT_PLAN_ID`
- [ ] In Flutterwave webhooks, point the URL at `https://breachverdict.com/flutterwave-webhook`
- [ ] Set a random webhook secret hash in Flutterwave and `FLUTTERWAVE_WEBHOOK_SECRET`
- [ ] Set `BILLING_PROVIDER=flutterwave` and configure `SUPPORT_EMAIL` / `LEGAL_ENTITY_NAME`
- [ ] Optionally configure Resend (`RESEND_API_KEY`, `FROM_EMAIL`) for emailed license keys
- [ ] Buy your own product with a real card in Flutterwave test mode first
- [ ] Confirm the checkout redirects back, issues a license key, and signs you in
- [ ] Cancel the test subscription and confirm `subscription.cancelled` revokes access
- [ ] Resubscribe and confirm access is restored

## Phase 3: Pre-Launch (Day 2-3)
- [ ] Buy `BreachVerdict.com` or the chosen alternative and point it at Render using guide 09
- [ ] Add domain to Resend and verify (for branded emails)
- [ ] Write your "founder story" post (see 04)
- [ ] Prepare 10 real vendor names people will search for
- [ ] Test on mobile

## Phase 4: Launch (Week 3)
- [ ] Post in r/healthIT (use 01 launch post)
- [ ] Post in 3 HIMSS Facebook groups (use 01)
- [ ] Post in LinkedIn "Healthcare IT Administrators" group
- [ ] DM 20 healthcare IT admins (use 03 DM script)
- [ ] Comment helpfully on 5 recent HIPAA breach threads, link tool

## Phase 5: Week 2-4 After Launch
- [ ] Reply to every comment within 12 hours
- [ ] Collect 3 testimonials, add to landing page
- [ ] If 1+ paying customer: move to an always-on instance (Render paid or Railway) and keep the same `DATABASE_URL`
- [ ] If no customers after 30 days: post in 5 more groups, revisit positioning
