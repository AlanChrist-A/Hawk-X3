/*
 * InwardAndRefundTest.java - money arriving from other banks, and refunds of both kinds.
 *
 * What it proves (Phase 3):
 *   - an inward payment from the switch credits the receiver once (INWARD_CREDIT journal)
 *   - a closed account rejects it (truth: FAILED); an unknown account is rejected and not saved
 *   - the same RRN delivered many times, even at the same moment, credits only once (H5)
 *   - a refund of an outward payment arrives as a NEW linked inward payment; the original
 *     becomes REFUNDED; a second refund of the same payment is refused
 *   - an on-us refund writes a NEW ON_US_REFUND journal, only once, even when called in parallel
 *   - refunds that cannot be honoured are refused (outward via API, receiver has no money)
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.service.InwardService.InwardRequest;
import com.hawkx3.ledger.service.InwardService.InwardResult;
import com.hawkx3.ledger.support.NetworkTestBase;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.client.HttpClientErrorException; // A 4xx answer from the switch.

import java.time.Duration;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import static com.hawkx3.ledger.support.TruthCheck.assertMatchesTruth;
import static com.hawkx3.ledger.support.TruthCheck.expectedBalance;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class InwardAndRefundTest extends NetworkTestBase {

    private static final Duration LIMIT = Duration.ofSeconds(15);

    @Autowired InwardService inward; // For direct "the switch sent it again" tests.

    @Test
    void inwardPaymentCreditsTheReceiverOnce() throws Exception {
        // A new customer for this test only.
        UUID b = customer(0);
        String rrn = sw.inward(b, 25_000);
        assertThat(sw.awaitDelivered(rrn, LIMIT)).isEqualTo("SUCCESS");
        PaymentView p = payments.find(owner.sql().sql("SELECT id FROM payments WHERE rrn = ?").param(rrn).query(UUID.class).single()).orElseThrow();
        assertThat(p.type()).isEqualTo("INWARD");
        // Finished: the money has moved.
        assertThat(p.state()).isEqualTo(PaymentState.POSTED);
        assertThat(p.counterparty()).isEqualTo("someone@otherbank");
        // These journals were written, in this order, and no others.
        assertThat(p.journals()).extracting(JournalRef::kind).containsExactly("INWARD_CREDIT");
        // The balance must be exactly right.
        assertThat(balance(b)).isEqualTo(25_000L);
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(rrn));
    }

    @Test
    void closedAccountRejectsAndUnknownAccountIsNotSaved() throws Exception {
        // A new customer for this test only.
        UUID closed = customer(0);
        owner.sql().sql("UPDATE accounts SET status = 'CLOSED' WHERE id = ?").param(closed).update();
        String rrn1 = sw.inward(closed, 1_000);
        assertThat(sw.awaitDelivered(rrn1, LIMIT)).isEqualTo("FAILED"); // Hawk said REJECTED.
        String state = owner.sql().sql("SELECT state || ':' || failure_reason FROM payments WHERE rrn = ?").param(rrn1).query(String.class).single();
        assertThat(state).isEqualTo("FAILED:RECEIVER_CLOSED");
        // The balance must be exactly right.
        assertThat(balance(closed)).isZero();

        String rrn2 = sw.inward(UUID.randomUUID(), 1_000); // No such account at Hawk.
        assertThat(sw.awaitDelivered(rrn2, LIMIT)).isEqualTo("FAILED");
        long rows = owner.sql().sql("SELECT count(*) FROM payments WHERE rrn = ?").param(rrn2).query(Long.class).single();
        assertThat(rows).isZero(); // Nothing to save: there is no account to link it to.
        assertMatchesTruth(owner.sql(), sw, List.of(rrn1, rrn2));
    }

    @Test
    void theSameRrnDeliveredManyTimesAtOnceCreditsOnce() throws Exception {
        // A new customer for this test only.
        UUID b = customer(0);
        String rrn = "TESTDUP" + UUID.randomUUID().toString().substring(0, 8).toUpperCase(); // Not from the switch: direct calls.
        InwardRequest req = new InwardRequest(rrn, b, 3_000, "dup@otherbank", null);
        // Several threads, so that things really happen at the same time.
        ExecutorService pool = Executors.newFixedThreadPool(8);
        Set<UUID> ids = new HashSet<>();
        try {
            List<Future<InwardResult>> futures = new ArrayList<>();
            for (int i = 0; i < 20; i++) futures.add(pool.submit(() -> inward.receive(req)));
            for (Future<InwardResult> f : futures) {
                // Wait for each one. An error inside a thread would show up here.
                InwardResult r = f.get();
                assertThat(r.result()).isEqualTo("ACCEPTED");
                ids.add(r.paymentId());
            }
        } finally {
            // Always stop the threads, also after a failure.
            pool.shutdownNow();
        }
        assertThat(ids).hasSize(1); // Every repeat got the SAME payment back.
        assertThat(balance(b)).isEqualTo(3_000L); // Credited once.
    }

    @Test
    void outwardRefundArrivesAsANewLinkedInwardPaymentOnlyOnce() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Send money to another bank.
        PaymentView original = payOut(key(), a, 12_000).payment();
        // Finished: the money has moved.
        assertThat(original.state()).isEqualTo(PaymentState.POSTED);
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(38_000L);

        String refundRrn = sw.refund(original.rrn()); // The other bank sends the money back.
        assertThat(sw.awaitDelivered(refundRrn, LIMIT)).isEqualTo("SUCCESS");
        assertThat(payment(original.id()).state()).isEqualTo(PaymentState.REFUNDED);
        UUID refundId = owner.sql().sql("SELECT id FROM payments WHERE rrn = ?").param(refundRrn).query(UUID.class).single();
        PaymentView refund = payment(refundId);
        assertThat(refund.type()).isEqualTo("INWARD");
        assertThat(refund.originalPaymentId()).isEqualTo(original.id()); // Linked to what it refunds.
        assertThat(refund.journals()).extracting(JournalRef::kind).containsExactly("OUTWARD_REFUND");
        assertThat(balance(a)).isEqualTo(50_000L); // Money back.

        assertThatThrownBy(() -> sw.refund(original.rrn())).isInstanceOf(HttpClientErrorException.class); // Only once.
        assertMatchesTruth(owner.sql(), sw, List.of(original.rrn(), refundRrn));
        assertThat(balance(a)).isEqualTo(expectedBalance(sw, a, 50_000));
    }

    @Test
    void onUsRefundWritesOneNewJournalEvenInParallel() throws Exception {
        // A new customer for this test only.
        UUID customer = customer(50_000);
        UUID merchant = accounts.open("phase3 test merchant", "MERCHANT", 0).id();
        PaymentView paid = payments.payOnUs(key(), new PaymentRequest("ON_US", customer, merchant, 20_000)).payment();

        // Several threads, so that things really happen at the same time.
        ExecutorService pool = Executors.newFixedThreadPool(8);
        try {
            List<Future<PaymentView>> futures = new ArrayList<>();
            for (int i = 0; i < 10; i++) futures.add(pool.submit(() -> payments.refund(paid.id())));
            // Wait for each one. An error inside a thread would show up here.
            for (Future<PaymentView> f : futures) assertThat(f.get().state()).isEqualTo(PaymentState.REFUNDED);
        } finally {
            // Always stop the threads, also after a failure.
            pool.shutdownNow();
        }
        // These journals were written, in this order, and no others.
        assertThat(payment(paid.id()).journals()).extracting(JournalRef::kind).containsExactly("ON_US", "ON_US_REFUND");
        // The balance must be exactly right.
        assertThat(balance(customer)).isEqualTo(50_000L);
        assertThat(balance(merchant)).isZero();
    }

    @Test
    void refundsThatCannotBeHonouredAreRefused() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        UUID merchant = accounts.open("phase3 test merchant", "MERCHANT", 0).id();
        UUID other = customer(0);
        // Outward payments are refunded by the OTHER bank, never through our refund endpoint.
        PaymentView out = payOut(key(), a, 1_000).payment();
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> payments.refund(out.id())).isInstanceOf(LedgerErrors.RefundNotAllowed.class);
        // The merchant already spent the money, so it cannot pay the refund (H6: no overdraft).
        PaymentView paid = payments.payOnUs(key(), new PaymentRequest("ON_US", a, merchant, 5_000)).payment();
        payments.payOnUs(key(), new PaymentRequest("ON_US", merchant, other, 5_000));
        assertThatThrownBy(() -> payments.refund(paid.id())).isInstanceOf(LedgerErrors.RefundNotAllowed.class);
        assertThat(payment(paid.id()).state()).isEqualTo(PaymentState.POSTED); // Unchanged.
        // Unknown payment.
        assertThatThrownBy(() -> payments.refund(UUID.randomUUID())).isInstanceOf(LedgerErrors.UnknownPayment.class);
    }
}
