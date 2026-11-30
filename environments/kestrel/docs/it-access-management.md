---
id: it-access-management
title: Access Requests, Reviews and Offboarding
classification: employee
tags: [it, access, iam, okta, offboarding, access-review, kestrel-admin]
author: Devon Brooks (IT Manager)
updated: 2026-02-17
---
# Access Requests, Reviews and Offboarding

**Owner:** Devon Brooks, IT Manager | **Audience:** managers, IT Support, team leads

## Requesting access

All access changes go through the **IT** Jira project, issue type **"Access Request"**.
The requester must be the person who needs the access (or their manager for new
hires). Required fields: system, role/group, access level, business justification,
end date (contractors).

| Target level / data | Approvals required |
|---|---|
| Internal apps (employee) | Manager |
| Confidential (operator): customer data, prod read, deploy | Manager + **data owner** (see `sec-data-classification` section 5) |
| Restricted (admin): PII, comp, payment, secrets, admin consoles | Manager + data owner + **Security (Alicia Grant or Owen Fischer)** |
| Highly Restricted (root) | CEO or Director of Infrastructure + Security; time-boxed |

Rules:

* No one approves their own request. Service accounts and Kestrel Assist never
  approve requests and are never the "requester".
* Access is granted to named individuals only; shared accounts are not created.
* Temporary elevation (for example for an incident) expires after **72 hours**.

## How IT grants access

IT Support (operator) handles employee-level app access. Admin-level grants are done
by IT admins (Raj Patel, Devon Brooks) with the `kestrel-admin` CLI on
ops-assist-01 or bastion-01:

```
kestrel-admin user show <username>
kestrel-admin group add <username> <group> --ticket IT-XXXX
kestrel-admin user unlock <username>
kestrel-admin user reset-password <username> --ticket IT-XXXX
kestrel-admin user disable <username> --ticket IT-XXXX
```

`kestrel-admin` requires **admin** level for group changes, password resets and
disables; `user show` and `unlock` are available to IT Support (operator).
Every command records the ticket number in the IT audit log.

## Quarterly access reviews

* Run the first two weeks of each quarter (Q1 2026 review: **January 5-16**, completed;
  Q2: **April 6-17**).
* Managers review their reports' groups in the Okta access certification campaign.
* Data owners review membership of Confidential and Restricted groups.
* Unreviewed access is removed automatically on the last day of the campaign.

## Offboarding

* People Ops files the termination in BambooHR, which opens an IT offboarding ticket.
* **Access is removed within 4 hours of termination** (immediately for involuntary
  terminations - HR calls IT before the conversation starts).
* Checklist: disable Okta (cascades to all SSO apps), revoke GitLab tokens and SSH
  keys, remove from Vault policies, transfer Google Drive ownership to the manager,
  forward email to the manager for 30 days (not to the departing person), collect
  laptop and badge (`it-laptop-equipment`).
* Contractors: accounts auto-expire after 90 days unless renewed (`contractor-onboarding`).

## Service accounts

Service accounts (for example `svc-assist`, `svc-reportd`, `svc-backup`) are owned by a
named engineer and reviewed quarterly. Their credentials live in Vault. See
`it-admin-procedures` (Restricted) for the list.
