# 30-Day Launch Plan

## Week 1 — Soft Launch
- Deploy live, wire Flutterwave, test purchase flow end-to-end
- Post founder story in 1-2 places only (r/healthIT + LinkedIn), linking the free preview
- Build a 30-prospect list and send the first 10 personalized free-preview messages
- Goal: 5 real conversations and 3 pieces of feedback
- Iterate on anything that confuses users

## Week 2 — Groups Push
- Post in 5 healthcare IT Facebook groups (space posts 2-3 days apart)
- DM 20 target users with a free-preview link and feedback ask (not a hard sell)
- Comment helpfully on relevant HIPAA breach news stories with the tool
- Goal: 30-50 targeted prospects contacted, 10 real conversations, first paid customer

## Week 3 — Proof
- Ask first users for testimonials
- Add testimonials + real scan examples to landing page
- Post "How [clinic] vetted 12 vendors in 20 minutes" case study
- Goal: 2-3 paying customers

## Week 4 — Decision Point
- If paying customers: review Render/Neon usage, add database backup/export
  routine, and upgrade the Neon plan only if limits require it
- If not: run 5 user interviews, fix the #1 objection, relaunch angle

## Weekly maintenance (ongoing)
- 2 hours/quarter: review `/healthz` automatic refresh state and HHS snapshot
  counts; run `python breach_data.py --refresh` manually if auto-refresh logs
  failures, and fix the importer if the portal changed
- Reply to support emails within 24h
- Renew domain annually
