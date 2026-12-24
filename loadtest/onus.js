// onus.js - load test: on-us payments at a steady rate (Phase 14). Needs a running ledger (uv run hawk live is enough).
// Run:  docker run --rm -i -v "E:/Projects-Websites/Hawk-X3/loadtest:/t" grafana/k6:0.55.0 run /t/onus.js
// Target from ARCHITECTURE.md section 16: p99 under 100 ms on this laptop.
import http from "k6/http";
import { check } from "k6";

const LEDGER = __ENV.LEDGER || "http://host.docker.internal:8080";
const JSON_BODY = { headers: { "Content-Type": "application/json" } };

export const options = {
  summaryTrendStats: ["avg", "med", "p(95)", "p(99)", "max"],
  scenarios: {
    steady: { executor: "constant-arrival-rate", rate: Number(__ENV.RATE || 50), timeUnit: "1s", duration: __ENV.FOR || "60s", preAllocatedVUs: 50 }, // CHANGE ME
  },
  thresholds: { "http_req_duration{kind:payment}": ["p(99)<100"], checks: ["rate==1"] },
};

export function setup() { // 50 accounts, so the load is spread like real customers.
  return Array.from({ length: 50 }, (_, i) => http.post(`${LEDGER}/v1/accounts`,
    JSON.stringify({ name: `load ${i}`, kind: "CUSTOMER", openingDepositPaise: 100000000 }), JSON_BODY).json("id"));
}

export default function (accounts) {
  const from = Math.floor(Math.random() * accounts.length);
  const to = (from + 1 + Math.floor(Math.random() * (accounts.length - 1))) % accounts.length; // Never the same account.
  const r = http.post(`${LEDGER}/v1/payments`,
    JSON.stringify({ type: "ON_US", fromAccount: accounts[from], toAccount: accounts[to], amountPaise: 100 + Math.floor(Math.random() * 9000) }),
    { headers: { "Content-Type": "application/json", "Idempotency-Key": `k6-${__VU}-${__ITER}-${Date.now()}` }, tags: { kind: "payment" } });
  check(r, { posted: (x) => x.status === 201 && x.json("state") === "POSTED" });
}
