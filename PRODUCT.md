# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Two groups, confirmed by the owner on Dec 23, 2026:
- Bank and payments engineers, who want the real mechanism: queues, delays, retries, checks.
- People with no technical background, who should learn how a bank keeps money safe by watching and trying it.

## Product Purpose
Hawk X3 is a simulated UPI bank ledger. It moves money, survives crashes and fraud, and then proves every paisa is still right.
Success: a visitor runs a simulation of their own choice, sees what happened to the money, and can say why nothing was lost.

## Positioning
You may kill any part of the bank while money is moving. The same payment sent 100 times moves once, and 22 checks compare the books with the network, Kafka and the lake afterwards.

## Operating Context
- Live version: `uv run hawk live` on the owner's laptop, http://127.0.0.1:8070. Its controls act on a real ledger, Kafka and risk worker.
- Public version: static files on Cloudflare, no backend. Visitors run a simulated bank inside their browser, and it must be labelled as a browser model. A recording of a real run also exists.

## Capabilities and Constraints
- A payment has two sides (debit and credit) that must be equal. Payments to other banks can be pending, posted or reversed.
- Actions: mule attack, kill the risk worker, kill the ledger, break the network, send one payment 100 times, settle with mistakes, pause traffic, run the proof, clear an account.
- The live bank has 40 customers, 5 shops and 3 mules. Amounts are in paise and shown in rupees with Indian digit grouping.
- Free hosting only. No server for the public version.

## Brand Commitments
- Name: Hawk X3.
- The owner rejected the previous look: dark boxes, static page, no personality, and its layout, theme and font. Nothing generic. Highly animated, with animated steps and navigation.

## Evidence on Hand
- 12 of 12 chaos scenarios passed with 22 of 22 checks after each (Dec 23, 2026, one laptop).
- `web/public/recording.json`: 249 real frames of one drill.
- Must not be invented: customers, real bank partners, production use, benchmarks beyond docs/.

## Product Principles
1. Money is the main character: show where it is at every moment.
2. Cause, then effect: every action a visitor takes has a visible result.
3. Plain words first, the technical name one level deeper.
4. Never present the browser model as the real bank.

## Accessibility & Inclusion
Keyboard use, reduced motion, readable contrast and small screens. Colour never carries a meaning alone.
