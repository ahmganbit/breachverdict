# Support FAQ (paste into your site / email replies)

**Where does the breach data come from?**
The HHS Office for Civil Rights breach portal (the "Wall of Shame") — the
official public record of reported healthcare breaches.

**How current is the data?**
The app ships with a snapshot of the official HHS OCR breach portal and checks
it locally, so scans are instant. Once the snapshot is 30 days old, the app
automatically refreshes it from HHS in the background. The current retrieval
date is shown on the landing page and dashboard.

**Will my license survive a server restart or redeploy?**
Yes, when the deployment is connected to its PostgreSQL database. If the
database is unavailable, the service stops with a configuration error rather
than unlocking paid features. Contact support if sign-in fails after a deploy.

**Can I try it before paying?**
Yes. The landing page includes a free preview that shows the screening score and
matching-report count for up to three scans per day per browser session. Full
reports—including named entities, detailed evidence, action checklist, and PDF
download—require the $79/month subscription. You can also view a full sample PDF
without signing in.

**Is this legal advice?**
No. Reports support your HIPAA Security Risk Analysis documentation. Final
compliance decisions rest with your compliance officer / counsel.

**My vendor shows "no breach history" — are they safe?**
It means there is no matching name in the HHS breach report list at that time —
a useful signal, but not a guarantee. The HHS list covers reported breaches
affecting 500 or more individuals and names the reporting entity. It may not
list every third-party vendor involved. Always complete full vendor due
diligence (BAA, SOC 2, etc.).

**How do I cancel?**
Cancel anytime using the subscription cancellation link in Flutterwave's emails
or by contacting support. Access ends when Flutterwave confirms the cancellation;
no further charges occur.

**Can I get reports for multiple vendors at once?**
Yes — unlimited scans are included. Scan vendors one at a time and download
each PDF for your compliance file.

**Do you offer refunds?**
Email support within 14 days of your first charge and we'll make it right.
