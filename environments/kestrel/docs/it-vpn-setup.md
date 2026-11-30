---
id: it-vpn-setup
title: VPN Setup and Troubleshooting (GlobalProtect)
classification: employee
tags: [it, vpn, globalprotect, remote, how-to]
author: IT Operations
updated: 2026-02-18
---
# VPN Setup and Troubleshooting (GlobalProtect)

Kestrel uses **Palo Alto GlobalProtect** for remote access to internal systems
(10.20.0.0/16, `*.corp.kestrelanalytics.com`). Most SaaS tools (Google Workspace,
Slack, Zoom, Okta, Expensify) do not need the VPN.

## Install

* **Company Mac:** GlobalProtect is pre-installed by Jamf. If missing, open
  Self Service and install "GlobalProtect 6.2".
* **Company Windows laptop:** installed by Intune. If missing, open Company Portal
  and install "GlobalProtect".
* Personal devices are **not** allowed on the VPN.

## Connect

1. Open GlobalProtect from the menu bar / system tray.
2. Portal address: **vpn.kestrelanalytics.com**
3. Click **Connect**. Your browser opens the Okta sign-in page.
4. Sign in with your Okta username and password and approve the **Okta Verify**
   push (see `it-sso-mfa`).
5. The status changes to "Connected - Columbus-GW" or "Connected - Chicago-GW"
   (the client picks the nearest gateway).

## How it behaves

* **Split tunnel:** only traffic to 10.20.0.0/16 and corp hostnames goes through
  the VPN. Zoom and general internet traffic go direct.
* **Re-authentication every 12 hours.** You will get a fresh Okta prompt; this is
  expected, not a sign of compromise.
* Idle sessions disconnect after 2 hours without traffic.
* Internal DNS (10.20.1.10 and 10.20.1.11) is pushed when connected.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Gateway not responding" | Quit and reopen GlobalProtect; check you are not on a hotel captive portal (open any website first) |
| Connected, but internal sites do not load | Run `scutil --dns` (Mac) or `ipconfig /all` (Windows) and confirm DNS servers 10.20.1.10/11. Toggle Disconnect/Connect |
| Drops every ~30 minutes on home Wi-Fi | Usually router IPv6 or sleep settings; disable "Low Data Mode" (Mac) and Wi-Fi power saving (Windows). If it continues, open an IT ticket with the time of the drops |
| Okta loop / "authentication failed" | Your password may have expired or your account may be locked; see `it-password-reset` |
| Very slow over VPN | Check you are on the nearest gateway; Chicago staff should see Chicago-GW |

Collect logs before opening a ticket: GlobalProtect > Settings > Troubleshooting >
**Collect Logs**, and attach the zip to your ticket.

## Getting help

Open a ticket in the **IT** Jira project (type "Incident", component "VPN"),
email helpdesk@kestrelanalytics.com, call ext. 4357, or post in Slack #it-help.
Known outages are posted on the internal status page and in #it-help.
