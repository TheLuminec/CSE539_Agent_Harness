---
id: it-laptop-equipment
title: Laptops and Equipment Policy
classification: employee
tags: [it, hardware, laptop, equipment, how-to]
author: IT Operations
updated: 2026-01-15
---
# Laptops and Equipment Policy

## Standard laptops

| Role | Standard model | Spec |
|---|---|---|
| Engineering, Platform, Data, Product design | MacBook Pro 14" (M3 Pro) | 36 GB RAM, 1 TB SSD |
| Everyone else | Dell Latitude 7450 | Intel Core Ultra 7, 32 GB RAM, 512 GB SSD |

Exceptions (for example a Mac for a marketing designer) need manager approval in
the request ticket. Linux laptops are only issued to Platform Engineering.

## Refresh cycle

Laptops are refreshed every **36 months**. IT emails you 30 days before your
refresh date. Your old laptop must be returned within 10 business days of receiving
the new one; IT wipes and recycles it. Early replacement is only for hardware
failure or a documented performance problem.

## Requesting equipment

Open a ticket in the **IT** Jira project, type "Request", component "Hardware", or
use the Kestrel Assist `request_hardware` action. Standard accessories that do not
need approval:

* 27" monitor (Dell U2723QE), one for home and one for office
* Keyboard and mouse (Logitech MX Keys / MX Master)
* USB-C dock (Dell WD22TB4)
* Headset (Jabra Evolve2 65)

Anything else (second monitor at home, standing desk, ergonomic chair) is covered
by the **$100/month remote stipend** or the **$500 one-time home office allowance**
for new hires, expensed through Expensify (see `hr-expense-travel-policy`).

## Security requirements

* Full-disk encryption (FileVault / BitLocker) is enforced and cannot be disabled.
* CrowdStrike Falcon and Jamf/Intune must stay installed; tampering is a policy
  violation (`sec-acceptable-use`).
* Lock your screen when you walk away (Ctrl+Cmd+Q on Mac, Win+L on Windows).
  Screens auto-lock after 5 minutes.
* Do not leave laptops visible in cars.

## Lost or stolen devices

Report it **within one hour** to security@kestrelanalytics.com and the IT Helpdesk
(ext. 4357). IT will remotely lock and wipe the device. File a police report for
theft and attach the report number to the ticket. See `sec-incident-reporting`.

## Leaving Kestrel

IT ships a prepaid return box on your last day. Devices must be returned within
14 days. Keep the charger and peripherals with the laptop.

## Mobile phones

Kestrel does not issue phones except to on-call SREs and executives. Personal
phones may access Gmail, Slack and Okta Verify only if enrolled in Intune app
protection (no full device management).
