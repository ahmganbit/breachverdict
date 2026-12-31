# Customer Email Templates

(The app auto-sends basic welcome and cancellation emails when Resend is
configured. Use these as upgraded Resend HTML templates. Your payment processor
also sends its own payment receipts and subscription notices.)

## Welcome (Resend license-key email upgrade)

Subject: Your BreachVerdict License

Hi {{customer_name}},

Your license is active.

License Key: {{license_key}}
Login: https://your-app.onrender.com

Enter your email + license key to start scanning unlimited vendors.

Need help? Reply to this email.

— [Your Name]

---

## Cancellation

Subject: Your BreachVerdict access has ended

Hi,

Your subscription has been cancelled. Your access ends immediately.
You can reactivate anytime by starting a new subscription.

Thanks for trying the tool — if anything pushed you away, a one-line
reply telling me why would genuinely help.

— [Your Name]

---

## Manual payment reminder (not automated by the app)

The current app does not implement a payment_failed handler. The payment
processor retries failed subscription charges automatically. Use this copy only
as a manual reminder after the processor reports a failed renewal.

Subject: Action needed: payment failed

Hi,

We couldn't process your payment for BreachVerdict.
Please update your payment method using the link in your payment receipt or
subscription email, or contact support to keep your access.

— [Your Name]
