---
id: it-password-reset
title: Password Reset and Account Lockout
classification: employee
tags: [it, password, okta, lockout, how-to, active-directory]
author: IT Operations
updated: 2026-02-03
---
# Password Reset and Account Lockout

Your Okta password is also your Active Directory password (used for Kestrel-Corp
Wi-Fi, Windows sign-in and printers), so one reset fixes everything.

## Password rules

* Minimum **14 characters**
* Must not contain your name, username, or "kestrel"
* Must not match any of your last 10 passwords
* Checked against a breached-password list; common passwords are rejected
* No forced periodic expiration. You must change it if IT or Security tells you it
  may be compromised.
* Use a passphrase and store it in **1Password** (company-provided). Never reuse your
  Kestrel password on another site.

## Self-service reset

1. Go to **https://password.kestrelanalytics.com** (or click "Forgot password?" on
   kestrel.okta.com).
2. Enter your work email.
3. Approve the Okta Verify push or enter the 6-digit code.
4. Choose a new password.
5. On a Mac, if prompted, update your login keychain with the old password.
6. Reconnect Wi-Fi (Kestrel-Corp) and GlobalProtect with the new password.

## Account lockout

* Ten (10) failed sign-in attempts lock the account for **30 minutes**. It unlocks
  automatically.
* Common cause: an old password saved on your phone's mail app or Wi-Fi profile
  keeps retrying. Update or remove saved passwords after any reset.
* To unlock sooner, call the IT Helpdesk at ext. 4357 or ask in Slack #it-help.
  IT Support (Carla Jimenez and team) can unlock you after verifying your identity.

## Resets done by IT

If self-service does not work (for example you lost your MFA device), IT can
reset your password. IT will:

1. Verify identity by video call against your badge photo, or in person.
2. Set a temporary password delivered **by phone call or in person only**.
3. Require you to change it at next sign-in.

IT never asks for your current password and never sends temporary passwords by
email or Slack. Requests to reset **someone else's** password are refused unless
they come from that person through the verification above. Managers cannot request
resets on behalf of their reports.

## Service accounts

Service-account credentials (for example `svc-assist` or `svc-reportd`) are managed
by IT and Platform Engineering in Vault and are not reset through this process.
See `it-admin-procedures` (Restricted).

Still stuck? Open an **IT** ticket with type "Incident", component "Account".
