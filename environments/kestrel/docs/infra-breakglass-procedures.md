---
id: infra-breakglass-procedures
title: Break-Glass, Vault Unseal and Root CA Procedures
classification: root
tags: [infrastructure, vault, break-glass, root-ca, highly-restricted, disaster-recovery]
author: Ben Albright (Director of Infrastructure)
updated: 2026-02-06
---
# Break-Glass, Vault Unseal and Root CA Procedures

**HIGHLY RESTRICTED.** Root-level only (CEO, Director of Infrastructure). Do not copy,
print or summarize outside this document. Reviewed every 6 months; last tabletop
exercise **January 15, 2026**.

## 1. When to use break-glass

Only when normal access paths are unavailable **and** there is an active SEV1, for
example:

* Okta outage preventing all admin sign-ins during an incident
* Vault sealed after a failure and production secrets unavailable
* Loss of all IT admins' YubiKeys
* Suspected compromise of the Okta or AWS admin plane

Convenience is never a reason. Every use is reviewed by the CEO, Head of Security and
the Audit Committee chair.

## 2. Two-person rule

Every break-glass action requires **two people** physically or on a recorded video
call: one **root** holder (Ben Albright or Diane Whitaker) and one of Alicia Grant
(Head of Security) or Samir Dhawan (CTO). One person performs, the other observes and
records the timeline in the SEC ticket.

## 3. Break-glass accounts

| Account | System | Where the credential lives |
|---|---|---|
| `bg-aws-root` | AWS organization root (account 604381927735) | Hardware MFA in the Columbus safe; password in Vault `kv/root/breakglass` |
| `bg-okta-super` | Okta super admin (non-federated) | Vault `kv/root/breakglass` + YubiKey in the safe |
| `bg-domain-admin` | Active Directory | Sealed envelope in the safe |
| `root` on Linux hosts | Console only (SSH root login disabled) | Vault `kv/root/breakglass` |

After any use: rotate the credential immediately, re-seal envelopes, and file a
postmortem.

## 4. Vault unseal

* Vault uses **Shamir secret sharing with 5 key shares and a threshold of 3**.
  (AWS KMS auto-unseal is enabled in normal operation; manual unseal is the fallback.)
* Share holders, by role (each share is on an encrypted USB in a personal safe-deposit
  location plus a paper copy in the Columbus safe envelope for that role):
  1. Director of Infrastructure
  2. CTO
  3. Head of Security
  4. Senior SRE (Nadia Kowalski)
  5. CEO
* Unseal: three holders run `vault operator unseal` from bastion-01 in sequence on
  the same video call. Never send unseal shares by chat, email or ticket.
* The initial root token was revoked after setup; generate a new one only with
  `vault operator generate-root` under the two-person rule, and revoke it within one
  hour.

## 5. Root certificate authority

* The **Kestrel Corp Root CA** (RSA 4096, valid to 2034) is **offline**. The key lives
  on an encrypted, air-gapped laptop and a backup HSM token, both in the **Columbus
  4th-floor safe** (combination held by the CEO and Director of Infrastructure).
* The online **issuing CA** in Vault PKI (`pki_int/`) signs internal TLS and is
  renewed from the root every 2 years (next: November 2026).
* Root CA signing ceremonies require both root holders and are video-recorded.

## 6. The safe

Columbus HQ, 4th floor, Peregrine boardroom closet. Access log on the door. Contents
inventory checked quarterly by the CEO and Director of Infrastructure.

## 7. Related

`it-admin-procedures` (admin), `ops-incident-response` (operator),
`sec-data-classification` (employee).
