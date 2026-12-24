# 0012: Live scoring that can fail safely, and one page to watch it

**Date:** Dec 22, 2026. **Status:** accepted. **Phase:** 12.

## Decisions

### 1. The ledger does not know the risk worker exists

The worker reads the same Kafka topic as the lakehouse. If it dies, payments continue and it catches up later. **Cost:** the first payments of an attack go through, because scoring happens after posting. Blocking before posting would put a model in the critical path of every payment.

### 2. The worker may ask for one thing only

`POST /internal/risk/debit-block` sets `DEBIT_BLOCKED` or back to `ACTIVE`. It cannot move money. The worker's database login can write alerts and nothing else; a Java test checks every table.

### 3. Restart = read the topic again from the start

The worker saves no state. One alert per account per India day is a primary key, so a replay cannot repeat an alert, and an account a person has cleared is not blocked again.
**Limit:** start-up time and memory grow with history. A bigger bank needs saved histories (a feature store) and committed offsets.

### 4. The demo customers get a simulated past

The ledger opens empty, so every customer would look brand new, which is itself a mule sign. `warm_up()` gives the worker 45 days of simulated history that ends now. The ledger never sees it. The page says so at the bottom.

### 5. The Control API owns the processes it kills

`hawk live` starts the ledger and the worker itself, so the kill buttons hit exactly those processes and nothing else on the laptop.

### 6. A page with kill buttons and no login

| Attack | Guard |
|---|---|
| Another machine on the Wi-Fi | Listens on 127.0.0.1 only |
| A website you visit sends a request to localhost | Every POST needs the `X-Hawk` header, which a browser will not send across sites without permission |
| DNS rebinding (a website's name suddenly points to 127.0.0.1) | Requests for any other host name are refused |

### 7. The public demo is a recording

`hawk live --drill` saves one frame per second. The demo build of the same React page plays that file. It costs nothing, cannot be attacked, and says on screen that it is a recording.
