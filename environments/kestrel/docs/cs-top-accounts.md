---
id: cs-top-accounts
title: Top Accounts - Account Notes (Q1 2026)
classification: operator
tags: [customer-success, accounts, enterprise, renewals, confidential]
author: Laura Bennett (Director of Customer Success)
updated: 2026-03-06
---
# Top Accounts - Account Notes (Q1 2026)

**Confidential.** Account values and contact information for our largest customers.
Do not share outside Kestrel or with other customers (`sec-external-sharing`).
Reviewed in the Monday leadership meeting. Health definitions: `cs-renewal-playbook`.

## Summary

| Account | ARR | Plan | CSM | Renewal | Health |
|---|---|---|---|---|---|
| Meridian Foods Distribution | **$1,240,000** | Enterprise (Lens + Forecast) | Emily Carter | **2026-06-30** | **Amber** |
| Cascade Medical Supply | **$980,000** | Enterprise (Lens + Forecast) | Emily Carter | 2026-09-30 | Green |
| Great Lakes Cold Chain | **$860,000** | Enterprise (Lens) | Jamal Wright | **2026-04-30** | **Red** |
| Ridgeline Carriers | $610,000 | Enterprise (Lens + Audit) | Jamal Wright | 2026-11-30 | Green |
| Bluewater Intermodal | $540,000 | Enterprise (Lens) | Emily Carter | 2026-08-31 | Green |
| Summit Parcel | $455,000 | Enterprise (Lens + Forecast) | Jamal Wright | 2027-01-31 | Amber |

## Meridian Foods Distribution

* HQ Indianapolis, IN. ~2,100 inbound loads/day across 14 DCs.
* **Champion:** Marisol Vega, VP Supply Chain. **Economic buyer:** CFO (Thomas Reilly).
* **Executive sponsor at Kestrel:** Greg Holloway.
* **Why amber:** formal complaint in January about ETA accuracy on **Midwest lanes**
  (median error 71 minutes vs. 42 company-wide). forecast-engine v4.8 targets this;
  ship date mid-March. EBR scheduled for March 18.
* Renewal: 3-year proposal at 7% uplift, customer asking for flat pricing. Anything
  beyond 10% discount goes to Greg (`sales-pricing-discounting`).
* Pays by corporate card through PayLattice for Forecast add-on; Lens invoiced annually.

## Cascade Medical Supply

* HQ Portland, OR. Medical distribution, temperature-controlled lanes.
* Champion: Dr. Alan Brooks, Director of Logistics.
* Expanding into **Kestrel Audit** in Q2 (est. +$190,000 ARR); Daniel Kim scoping the
  carrier invoice integration.
* Strong NPS (9). Reference customer for the medical vertical.

## Great Lakes Cold Chain

* HQ Milwaukee, WI. Cold storage + reefer carrier network.
* **Red:** told Jamal on Feb 24 they are **evaluating Trackline**. Usage down 38% QoQ
  after their ops team reorganized. New VP Operations (Kara Lindqvist) is the decision
  maker.
* Plan: Laura Bennett and Greg Holloway meeting March 12; offer Forecast pilot at no
  cost for 90 days (needs CFO sign-off if counted as discount above 20%).

## Ridgeline Carriers

Carrier-side customer (asset-based truckload, Columbus). Uses Audit for shipper billing
reconciliation. Quiet and healthy.

## Bluewater Intermodal

Port drayage + rail, Norfolk, VA. Integration with two Class I railroads stable since
November. Upsell opportunity: Forecast.

## Summit Parcel

Regional parcel carrier. Amber due to an open P2 (webhook delivery delays, GitLab
issue #4821). Fix in notifier v2.14.

## Contacts and exports

Full contact lists are in the CRM (`contacts`). Bulk contact exports are Confidential
and stored only in `/srv/shared/cs/exports/` (operator access). Never email exports
to customers or partners.
