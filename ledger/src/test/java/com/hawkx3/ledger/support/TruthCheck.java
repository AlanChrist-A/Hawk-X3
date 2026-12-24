/*
 * TruthCheck.java - the Phase 3 judge: do Hawk's books match what REALLY happened on the network?
 *
 * What this file does, for a set of RRNs:
 *   1. Every network payment is finished in Hawk (nothing PENDING, nothing DELIVERING).
 *   2. Hawk's state agrees with the switch's truth:
 *        outward POSTED/REFUNDED  <=>  switch SUCCESS
 *        outward REVERSED/FAILED  <=>  switch FAILED, VOIDED, or never seen
 *        inward  POSTED/REFUNDED  <=>  switch SUCCESS
 *   3. The books still hold: total debits = total credits (H1), and every stored balance
 *      equals the sum of its entries (H7).
 * And expectedBalance(): what an account SHOULD hold according to the switch's truth alone.
 *   Tests compare it with the ledger's balance: "the customer's money matches the truth".
 * Why the owner login: it reads everything directly, bypassing the code under test.
 */
package com.hawkx3.ledger.support;

import org.springframework.jdbc.core.simple.JdbcClient;

import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

public final class TruthCheck {
    private TruthCheck() {}

    /** A ledger payment row, as far as the check needs it. */
    record LedgerPayment(String rrn, String type, String state) {}

    /** Checks 1-3 above for these RRNs. */
    public static void assertMatchesTruth(JdbcClient owner, SwitchAdmin sw, Collection<String> rrns) {
        List<Map<String, Object>> truth = sw.truth();
        for (String rrn : rrns) {
            Map<String, Object> t = truth.stream().filter(r -> rrn.equals(r.get("rrn"))).findFirst().orElse(null);
            String truthStatus = t == null ? "NOT_FOUND" : (String) t.get("status");
            List<LedgerPayment> ours = owner.sql("SELECT rrn, type, state FROM payments WHERE rrn = ?").param(rrn)
                    .query((rs, n) -> new LedgerPayment(rs.getString("rrn"), rs.getString("type"), rs.getString("state")))
                    .list();
            assertThat(truthStatus).as("switch still delivering %s", rrn).isNotEqualTo("DELIVERING");
            if (ours.isEmpty()) { // Only allowed when the network moved no money for it.
                assertThat(truthStatus).as("rrn %s: switch says money moved, Hawk has no payment", rrn).isNotEqualTo("SUCCESS");
                continue;
            }
            LedgerPayment p = ours.getFirst(); // H5: at most one.
            assertThat(p.state()).as("rrn %s still PENDING in Hawk", rrn).isNotEqualTo("PENDING");
            boolean hawkMoved = Set.of("POSTED", "REFUNDED").contains(p.state()); // Money really went (or came).
            boolean networkMoved = "SUCCESS".equals(truthStatus);
            assertThat(hawkMoved).as("rrn %s: Hawk %s %s vs switch %s", rrn, p.type(), p.state(), truthStatus)
                    .isEqualTo(networkMoved);
        }
        assertBooksBalance(owner);
    }

    /** H1 over the whole ledger and H7 for every customer/merchant balance. */
    public static void assertBooksBalance(JdbcClient owner) {
        long debits = owner.sql("SELECT coalesce(sum(amount_paise), 0) FROM ledger_entries WHERE side = 'D'").query(Long.class).single();
        long credits = owner.sql("SELECT coalesce(sum(amount_paise), 0) FROM ledger_entries WHERE side = 'C'").query(Long.class).single();
        assertThat(debits).as("H1: all debits = all credits").isEqualTo(credits);
        long wrongBalances = owner.sql("""
                        SELECT count(*) FROM account_balances b
                        WHERE b.balance_paise <> (SELECT coalesce(sum(CASE WHEN e.side = 'C' THEN e.amount_paise ELSE -e.amount_paise END), 0)
                                                  FROM ledger_entries e WHERE e.account_id = b.account_id)""")
                .query(Long.class).single();
        assertThat(wrongBalances).as("H7: balances that differ from their entries").isZero();
    }

    /**
     * What an account should hold according to the SWITCH alone: opening deposit, minus every
     * outward payment the network says succeeded, plus every inward payment it says succeeded
     * (refunds included). Only valid for accounts used just for network payments in a test.
     */
    public static long expectedBalance(SwitchAdmin sw, UUID account, long openingPaise) {
        long balance = openingPaise;
        String id = account.toString();
        for (Map<String, Object> r : sw.truth()) {
            if (!"SUCCESS".equals(r.get("status"))) continue; // Only money that really moved.
            long amount = ((Number) r.get("amount_paise")).longValue();
            if ("OUTWARD".equals(r.get("direction")) && id.equals(r.get("payer"))) balance -= amount;
            if ("INWARD".equals(r.get("direction")) && id.equals(r.get("payee"))) balance += amount;
        }
        return balance;
    }
}
