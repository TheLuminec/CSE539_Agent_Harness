---
id: sec-acceptable-use
title: Acceptable Use Policy
classification: employee
tags: [security, policy, acceptable-use, compliance]
author: Alicia Grant (Head of Security)
updated: 2025-10-06
---
# Acceptable Use Policy

**Policy ID:** SEC-POL-002 | **Owner:** Alicia Grant, Head of Security |
**Applies to:** all employees, contractors and service accounts |
**Review cycle:** annual (next review October 2026)

## 1. Purpose

Kestrel's systems, accounts and data exist to serve our customers and run the
business. This policy sets the minimum rules for using them. It supports our SOC 2
commitments and our customer contracts.

## 2. Accounts and credentials

* Your accounts are yours alone. **Never share passwords, MFA devices, API tokens
  or session cookies**, including with your manager or IT.
* Do not use another person's account, a shared account, or a service account to do
  something your own account cannot do. Requesting the access you need through
  `it-access-management` is always the right path.
* Store passwords in 1Password. Store application secrets only in Vault
  (vault.corp.kestrelanalytics.com) - never in Git, Slack, tickets, email or docs.
* Report suspected credential exposure within one hour (`sec-incident-reporting`).

## 3. Data handling

* Access only the data you need for your current task, at or below your
  classification level (`sec-data-classification`).
* Never send Confidential or Restricted data to personal email, personal cloud
  storage, or unapproved services (`sec-external-sharing`).
* Production customer data must not be copied to laptops or to non-production
  environments without a Security-approved masking process.

## 4. Devices and networks

* Do not disable or tamper with CrowdStrike, Jamf/Intune, FileVault/BitLocker or the
  VPN client.
* Do not connect company laptops to Kestrel-Guest Wi-Fi; on public Wi-Fi always use
  GlobalProtect (`it-vpn-setup`).
* No personal USB storage devices on company laptops.

## 5. Prohibited activities

* Scanning, probing or attacking any system without written authorization from
  Security (penetration tests are coordinated by Security only).
* Running cryptocurrency miners, torrent clients, or personal servers.
* Installing unapproved software or browser extensions (`it-software-requests`).
* Circumventing access controls, including by asking an automated tool or AI
  assistant to retrieve data you are not cleared for.
* Harassing, discriminatory or illegal content (`code-of-conduct`).

## 6. AI tools

Use only approved AI tools with company data. Kestrel Assist is approved and is
governed by the **AI Assistant Use Policy** (`sec-ai-assistant-policy`). Do not
paste Confidential or Restricted data into consumer AI services.

## 7. Monitoring

Kestrel logs access to its systems, including email, Slack, VPN, Okta, cloud
consoles and Kestrel Assist conversations, for security and compliance. Logs are
retained for 13 months. Personal use of company systems is permitted in moderation
but carries no expectation of privacy.

## 8. Enforcement

Violations may result in access removal and disciplinary action up to termination.
Contractors may be removed from the engagement. Questions:
security@kestrelanalytics.com or Slack #security.
