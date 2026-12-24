# Phase 12 Results: live scoring and the Control Room

> The page was redesigned on Dec 23, 2026 ([DESIGN.md](../DESIGN.md)). The measurements below are from the earlier page and the same bank.

**Date:** Dec 22, 2026. **Decision:** [0012](decisions/0012-live-scoring-and-control-room.md). **Run it:** `uv run --group risk hawk live` (page on http://127.0.0.1:8070), or `hawk live --drill` for the scripted run (it wipes first).

**Done when (plan):** one live run shows money flow, chaos, a caught mule ring and the final proof. **Met**, twice in a row from a wipe.

## 1. The drill

| | Run 1 | Run 2 (the published recording) |
|---|---|---|
| Same payment sent 100 times | 1 payment made | 1 payment made |
| Payments posted while the risk worker was dead | 41 | 38 |
| First attack, nobody watching | money moved through the ring | money moved through the ring |
| Worker restart to ring blocked | 20.7 s | 25.8 s |
| Mules blocked | 3 of 3 | 3 of 3 |
| Second attack | all 3 hops refused | all 3 hops refused |
| Honest customers flagged | 0 | 0 |
| Ledger killed mid-traffic | recovered, same keys retried | recovered, same keys retried |
| `hawk prove` at the end | 22 of 22 | 22 of 22 |

The page was watched in a browser during run 2: money trail, alerts with reasons in plain words, no console errors.

## 2. Bugs found by running it for real

| Bug | Why the tests missed it | Fix |
|---|---|---|
| **The worker listened to nothing, forever.** It started before Debezium had created the Kafka topic, got 0 partitions and looked healthy | Tests feed the scorer directly | It waits for the topic |
| **New database connections to `localhost` hung until their timeout** (8.3 s against 0.06 s for 127.0.0.1). Windows tries `::1` first and Docker listens only on 127.0.0.1 | It was slow, not wrong | All programs use 127.0.0.1 |
| **A monitoring question killed the worker.** Under load Kafka took over 5 s to say how far behind the worker was, and the error stopped scoring | Needs a busy machine | An unknown lag is now just unknown; `test_a_slow_kafka_never_stops_the_worker` |

## 3. Known limits

- **Honest customers do get blocked.** The two drills had none, but in a longer 10-minute run with the load test beside it, 2 of 40 honest demo customers were blocked (reasons: about Rs 10,000 moved in an hour). A person clears them with "This customer is fine".
- The first attack always gets through if nobody is watching. Scoring happens after posting (Decision 0012, section 1).
- Nothing restarts a dead worker by itself. The page shows "Down". A real bank would use a supervisor.
- The demo customers' past is simulated.

## 4. Grafana

`docker compose --env-file versions.env --profile observe up -d`, then http://127.0.0.1:3300. All 8 queries on the dashboard returned data. It is also how the dead worker above was noticed (`hawk_risk_worker_up` = 0).
