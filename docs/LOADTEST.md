# Load test: on-us payments (Phase 14)

**Tool:** k6 0.55, `loadtest/onus.js`. **Target (ARCHITECTURE section 16):** p99 under 100 ms. **Result: met in some runs, not reliably.**

## Dec 23, 2026, 02:20: a quieter laptop

Running: the ledger, Postgres, Kafka, Debezium and the switch. Not running: the risk worker, demo traffic, Spark. Other projects' containers were up but nearly idle; total CPU was about 28% before the test. k6 ran on the same laptop. 30-40 s of warm-up first; every run is listed.

| Asked for | Done | median | p95 | p99 | Target |
|---:|---:|---:|---:|---:|---|
| 10 / s | 9.7 / s | 40 ms | 62 ms | **77 ms** | met |
| 25 / s, run 1 | 24.3 / s | 36 ms | 55 ms | **76 ms** | met |
| 25 / s, run 2 | | 36 ms | 59 ms | **85 ms** | met |
| 25 / s, run 3 | | 61 ms | 143 ms | **423 ms** | missed |
| 50 / s, run 1 | 48.5 / s | 38 ms | 71 ms | **109 ms** | missed |
| 50 / s, run 2 | | 38 ms | 83 ms | **125 ms** | missed |
| 50 / s, run 3 | | 68 ms | 503 ms | **833 ms** | missed |
| 100 / s | 94.6 / s | 73 ms | 405 ms | **699 ms** | missed |

- **Every payment was right:** 15,309 of 15,309 answered correctly, warm-ups included. `hawk prove` afterwards: PROVED, 18 of 22 checks (the 4 lake checks were skipped). That evening the lake was caught up and all 22 passed.
- The third runs at 25 and 50 were back to back and much slower. Something slowed the laptop; the cause was not found.
- At 100 / s, k6 could not start 24 payments in time.

## Dec 22, 2026: the first test, on a full laptop

Here `hawk live` was running too, with the risk worker and demo traffic.

| Asked for | Done | Correct answers | median | p95 | p99 |
|---:|---:|---:|---:|---:|---:|
| 10 / s | 8.9 / s | 400 of 400 | 149 ms | 456 ms | **640 ms** |
| 25 / s | 22.8 / s | 1,001 of 1,001 | 160 ms | 1.12 s | **1.47 s** |
| 50 / s | 20.6 / s | 1,376 of 1,376 | 1.96 s | 3.69 s | **4.22 s** |

**What held:** not one wrong or failed payment. Afterwards total debits = total credits = 19,592,406,331 paise.

**What to know before using these numbers**

- The laptop was already at 100% CPU before the test began, with under 400 MB of memory free. Another project's containers and data job were running, and so were Hawk's own Kafka, Debezium, risk worker and demo traffic. k6 ran on the same machine.
- In Phase 2 the ledger alone did 263 payments a second on this laptop. So these figures show a crowded laptop, not the ledger's ceiling. They do not prove the target can be met either.

## Run it again

Start a ledger first (`uv run hawk live` is enough), then:

```powershell
docker run --rm -i -v "E:/Projects-Websites/Hawk-X3/loadtest:/t" grafana/k6:0.55.0 run /t/onus.js
```
