---
id: it-printing
title: Printing and Scanning
classification: employee
tags: [it, printer, papercut, how-to, office]
author: IT Operations
updated: 2025-12-04
---
# Printing and Scanning

Kestrel uses **PaperCut** secure release. You send a job to the shared queue, then
release it at any printer by tapping your badge. Jobs not released within **4 hours**
are deleted.

## Printers

| Printer | Location | Type |
|---|---|---|
| prn-cmh-3f-01 | Columbus, 3rd floor next to the large kitchen | Color, duplex, scanner, stapler |
| prn-cmh-4f-01 | Columbus, 4th floor near reception | Black & white, duplex, scanner |
| prn-chi-8f-01 | Chicago, 8th floor copy room | Color, duplex, scanner |

Print server: **print01.corp.kestrelanalytics.com**. You must be on Kestrel-Corp
Wi-Fi, wired office network, or the VPN to print.

## Adding the printer

* **Mac:** Self Service > "Kestrel Secure Print" installs the queue automatically.
* **Windows:** Company Portal > "Kestrel Secure Print", or in File Explorer go to
  `\\print01.corp.kestrelanalytics.com\Kestrel-Secure` and double-click the queue.

When prompted, sign in with your Okta username (without the domain) and password.

## Releasing a job

1. Walk to any printer listed above.
2. Tap your badge on the reader. First time only: enter your username and password
   on the screen to link your badge.
3. Select the job and press **Print**.

## Scanning

Tap your badge, choose **Scan to Me**. The PDF is emailed to your work address from
scanner@kestrelanalytics.com. Scan-to-USB is disabled.

## Confidential documents

* Only print Restricted documents (see `sec-data-classification`) when absolutely
  necessary, and collect them immediately.
* Use the locked gray **Shred-It bins** on each floor for anything Confidential or
  above. Do not use the open recycling bins.

## Problems

| Problem | Fix |
|---|---|
| Badge not recognized | Re-link: tap badge, choose "Register card" |
| Job not listed | Check you printed to "Kestrel-Secure", not a direct IP queue |
| Paper jam / toner | Columbus: Workplace keeps supplies in the 3F supply closet. Chicago: front desk |
| "Authentication required" loop on Mac | Delete the queue, re-install from Self Service |

Open an IT ticket (component "Printing") or ask in #it-help if a printer is down.
