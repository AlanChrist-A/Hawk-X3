// onus.js - load test: on-us payments at a steady rate (Phase 14). Needs a running ledger (uv run hawk live is enough).
// Run:  docker run --rm -i -v "E:/Projects-Websites/Hawk-X3/loadtest:/t" grafana/k6:0.55.0 run /t/onus.js
// Target from ARCHITECTURE.md section 16: p99 under 100 ms on this laptop.
import http from "k6/http";
import { check } from "k6";

// Where the ledger is. From inside Docker, the laptop is called host.docker.internal.
const LEDGER = __ENV.LEDGER || "http://host.docker.internal:8080";
const JSON_BODY = { headers: { "Content-Type": "application/json" } };

// The settings of k6, the load test tool.
export const options = {
  // Which numbers to show. p(99) = 99 of 100 payments were faster than this.
  summaryTrendStats: ["avg", "med", "p(95)", "p(99)", "max"],
  scenarios: {
    steady: { executor: "constant-arrival-rate", rate: Number(__ENV.RATE || 50), timeUnit: "1s", duration: __ENV.FOR || "60s", preAllocatedVUs: 50 }, // CHANGE ME
  },
  // The pass mark: 99 of 100 payments under 100 ms, and every single one correct.
  thresholds: { "http_req_duration{kind:payment}": ["p(99)<100"], checks: ["rate==1"] },
};

export function setup() { // 50 accounts, so the load is spread like real customers.
  // Runs once at the start: open 50 rich accounts.
  return Array.from({ length: 50 }, (_, i) => http.post(`${LEDGER}/v1/accounts`,
    JSON.stringify({ name: `load ${i}`, kind: "CUSTOMER", openingDepositPaise: 100000000 }), JSON_BODY).json("id"));
}

// Runs again and again: one payment between two of them.
export default function (accounts) {
  const from = Math.floor(Math.random() * accounts.length);
  const to = (from + 1 + Math.floor(Math.random() * (accounts.length - 1))) % accounts.length; // Never the same account.
  // A new key each time, because each one is a new payment.
  const r = http.post(`${LEDGER}/v1/payments`,
    JSON.stringify({ type: "ON_US", fromAccount: accounts[from], toAccount: accounts[to], amountPaise: 100 + Math.floor(Math.random() * 9000) }),
    { headers: { "Content-Type": "application/json", "Idempotency-Key": `k6-${__VU}-${__ITER}-${Date.now()}` }, tags: { kind: "payment" } });
  // 201 = created, and the money has moved.
  check(r, { posted: (x) => x.status === 201 && x.json("state") === "POSTED" });
}
