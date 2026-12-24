# DESIGN: Hawk X3

The bank is an airport. A payment is a flight, and its pass can be scanned once. Written from the finished page (Dec 24, 2026, second version).

## What stands for what

| On the page | In the bank |
|---|---|
| Plane | One payment |
| Boarding pass, scanned once | The payment and its idempotency key |
| Ledger building, barrier down | The ledger service, killed |
| Planes circling (holding pattern) | PENDING: the other bank has not answered |
| Plane flying back | REVERSED: the money returned |
| Security stand | FAILED: refused before money moved |

## Colours (all in `:root` of `web/src/style.css`)

- Sign yellow `#ffc800` with ink `#15181c`: taxiway signs, the one main action, the newest row, "Holding".
- Hall `#ecece6` and paper `#fdfdfb`: page and surfaces. Lines are thin and black.
- Tarmac `#2b2f35`: only where there is a runway (the header, the opening, the airfield).
- Grass `#cfdcc2` and taxiway `#c3c7c3`: the ground, quiet enough to read black text on.
- States: arrived `#0a7446`, holding `#7a5200`, returned `#1b57c4`, stopped `#c4211d`. Always icon + word + colour.

## Type

- Martian Mono, condensed to 75%: headings, signs, board, numbers. Every letter has the same width, like a printed pass.
- B612, drawn for Airbus cockpit screens: sentences.
- Atkinson Hyperlegible Next draws only the rupee sign, which the other two do not have.
- Smallest text 14 px (about 13 px on the phone's signs).

## The pieces

- **Header:** a runway with taxiway signs. Real airport rule: yellow on black means "you are here", black on yellow means "this way". A plane taxis to the sign you choose. On a phone the runway lies at the bottom.
- **Story (`Story.tsx`):** scrolling flies one payment through the bank in nine chapters. One number, `t`, drives everything, so scrolling back plays it backwards.
- **Boarding pass (`Watch.tsx`):** codes, amount, times, barcode, and the lines written in the books on the stub. "Explain this pass" sits near the top and says what happened to that one payment, with a note for each field.
- **Missions (`Break.tsx`):** one click, one disaster. Building your own is folded away under them.
- **Passport and money words (`Home.tsx`):** six stamps to collect, and eight banking words with an everyday comparison.

## Motion

- A letter on the board flips when it changes, and the plane of that payment does the same thing on the airfield.
- The board changes every 2.6 seconds and stops while somebody points at it or uses the keyboard in it.
- Mostly position and opacity move. "Pause motion", or "reduce motion" on the computer, makes the story jump from picture to picture instead of flying.

## Layout

- The pass stands left of the board from 1001 px. Below that it lies above the board.
- Under 860 px a board row becomes three short lines. The same number is in `Story.tsx` and `style.css`.

## Do not

- Do not call the browser model the real bank. The switch at the top right always says which one is on screen.
- Do not add number cards in a row, a sidebar, gradients, or dark boxes that are not a runway.
