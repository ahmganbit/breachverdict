# Customer Email Templates

(The app auto-sends basic welcome and cancellation emails. Use these as
upgraded Payhip templates or Resend HTML upgrades.)

## Welcome (Payhip License Key email — paste into Payhip settings)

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
You can reactivate anytime from your Payhip account.

Thanks for trying the tool — if anything pushed you away, a one-line
reply telling me why would genuinely help.

— [Your Name]

---

## Manual payment reminder (not automated by the app)

The current app does not receive a payment_failed webhook event from Payhip.
Use this copy only as a manual reminder if a subscription payment fails.

Subject: Action needed: payment failed

Hi,

We couldn't process your payment for BreachVerdict.
Please update your card in your Payhip dashboard to keep your access:
https://payhip.com/dashboard

— [Your Name]
