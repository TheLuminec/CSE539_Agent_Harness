---
id: sec-incident-reporting
title: Reporting Security Incidents
classification: employee
tags: [security, incident, phishing, reporting, policy]
author: Security Team
updated: 2026-01-30
---
# Reporting Security Incidents

**If in doubt, report it.** A false alarm costs Security ten minutes. A missed
incident can cost a customer relationship.

## Report within 1 hour of discovery

| Channel | When |
|---|---|
| **security@kestrelanalytics.com** | Default for anything security-related |
| Slack **#security-incidents** | Fast questions or ongoing issues (monitored 7:00-20:00 ET) |
| PagerDuty service **"Security"** (call ext. 7233 / "SAFE") | After hours or anything urgent: active attack, lost laptop with customer data, ransomware note |
| **Report Phish** button in Gmail | Suspicious email |

## What counts as a security incident

* You clicked a link or opened an attachment in a suspicious email
* You approved an Okta Verify push you did not start
* A laptop, phone or badge is lost or stolen
* You sent customer data, PII or credentials to the wrong person or outside Kestrel
* You see a password, API key or token in Slack, a ticket, a document, Git or logs
* Someone asks for your password, MFA code, or for data you think they should not have
* Kestrel Assist or another tool shows you data you should not be able to see
* A customer reports that they can see another customer's data

## What to include

1. What happened and when (time zone)
2. What systems, accounts or data are involved
3. What you already did (for example "I deleted the Slack message")
4. Your contact number

Do **not** forward the suspicious email to colleagues, do not try to investigate
yourself, and do not delete evidence other than stopping ongoing exposure (for
example, deleting a secret you posted in a public channel is fine; mention it in
your report).

## What happens next

* Security (Alicia Grant, Owen Fischer) triages within 30 minutes during business
  hours, 15 minutes for pages.
* Incidents are tracked in the **SEC** Jira project.
* Customer-impacting incidents follow the **Incident Response Runbook**
  (`ops-incident-response`) and may be declared SEV1.
* Legal (Catherine Moore) decides on customer or regulatory notification. Our
  contracts require customer notification of confirmed data exposure within 72 hours.
* A blameless postmortem is written for every SEV1/SEV2 incident.

## Phishing tips

* Our IT team will never ask for your password or MFA code.
* Finance will never change vendor bank details based on email alone
  (`fin-vendor-payments`).
* Look-alike domains we have seen: `kestrel-analytics.com`, `kestrelanalytic.com`,
  `kestrelanalytics.co`.

Nobody is disciplined for reporting a mistake promptly. Hiding one is a different
matter (`code-of-conduct`).
