---
id: it-sso-mfa
title: Single Sign-On (Okta) and MFA
classification: employee
tags: [it, sso, okta, mfa, security, how-to]
author: IT Operations
updated: 2026-01-27
---
# Single Sign-On (Okta) and Multi-Factor Authentication

All Kestrel applications sign in through **Okta** at **https://kestrel.okta.com**.
Your Okta username is your work email address (for example
emily.carter@kestrelanalytics.com).

## Applications behind Okta

Google Workspace (Gmail, Calendar, Drive), Slack, Zoom, Jira, Confluence-style
wiki (wiki.kestrelanalytics.com), GitLab, BambooHR, Expensify, Ramp, NetSuite,
Salesforce-to-CRM sync, Zendesk, Box, GlobalProtect VPN and the Kestrel Assist
web console. If an app is not on your Okta dashboard, request it - see
**Software Requests** (`it-software-requests`).

## MFA requirements

* MFA is **mandatory** for every account. There are no exceptions.
* Default factor: **Okta Verify push** on your phone.
* Backup factor: Okta Verify 6-digit code (works offline).
* **Admins** (IT, Security, Platform, Finance leadership - anyone at Restricted
  level, see `sec-data-classification`) must use a **YubiKey 5** hardware key as
  their primary factor. IT issues two keys per admin.
* SMS and voice factors are disabled.

## Enrolling Okta Verify

1. Install Okta Verify from the App Store or Google Play.
2. Sign in to kestrel.okta.com, go to **Settings > Security Methods > Okta Verify > Set up**.
3. Scan the QR code with the app.
4. Turn on "Number challenge" if prompted - you will be asked to tap the number
   shown on your screen.

## New phone

Before trading in the old phone, sign in to kestrel.okta.com and add the new
device under Security Methods. If you have already lost the old phone, call the
IT Helpdesk at ext. 4357. IT will verify your identity (video call with your badge
photo, or in person) before resetting MFA. **IT never resets MFA based on an email
or Slack message alone.**

## Push fatigue warning

If you receive an Okta Verify push you did not start, **tap "No, it's not me"**
and report it immediately to security@kestrelanalytics.com or Slack
#security-incidents (see `sec-incident-reporting`). Never approve a push to make
the prompts stop.

## Session lengths

* Okta session: 12 hours, then re-authenticate
* Google Workspace: 7 days on managed laptops
* Admin consoles (Okta admin, AWS, Vault): 1 hour, YubiKey required each time

Password rules and resets are covered in **Password Reset and Account Lockout**
(`it-password-reset`).
