/*
 * PaymentPropertyTest.java - property-based test: random payment sequences must match a simple model.
 *
 * What it proves: for ANY sequence of on-us payments jqwik invents, the real ledger ends up
 *   exactly where a tiny in-memory "model bank" says it should:
 *     - a payment POSTS if and only if the sender had enough money at that moment
 *     - every balance equals the model, and the total money never changes
 * Why property-based: hand-written examples only test cases we thought of. jqwik generates
 *   hundreds of random sequences and, if one fails, SHRINKS it to the smallest failing example.
 * Who uses it: ./mvnw test. jqwik-spring lets this class use Spring beans.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.core.PaymentState;
import net.jqwik.api.Arbitraries; // Builders for random values.
import net.jqwik.api.Arbitrary; // A generator of random values.
import net.jqwik.api.Combinators; // Combines several generators into one.
import net.jqwik.api.ForAll; // "Give me a random value for this parameter."
import net.jqwik.api.Property; // Marks a property (a rule checked on many random inputs).
import net.jqwik.api.Provide; // Marks a method that supplies a custom generator.
import net.jqwik.spring.JqwikSpringSupport; // Connects jqwik to Spring.
import org.springframework.beans.factory.annotation.Autowired;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

@JqwikSpringSupport // Let jqwik properties use @Autowired.
@LedgerSpringTest
class PaymentPropertyTest {

    @Autowired AccountService accounts;
    @Autowired PaymentService payments;

    private static final int PEOPLE = 4; // Accounts per try.
    private static final long START = 100_000; // Rs 1,000 each.

    /** One generated payment: who pays whom, and how much. */
    record Transfer(int from, int to, long amount) {}

    @Provide
    Arbitrary<List<Transfer>> transferLists() {
        Arbitrary<Integer> who = Arbitraries.integers().between(0, PEOPLE - 1); // Pick a person.
        Arbitrary<Long> amount = Arbitraries.longs().between(1, 60_000); // Up to Rs 600, so some payments must fail.
        return Combinators.combine(who, who, amount).as(Transfer::new) // Build one Transfer.
                .filter(t -> t.from() != t.to()) // Nobody pays themselves.
                .list().ofMinSize(1).ofMaxSize(25); // A sequence of 1 to 25 payments.
    }

    // CHANGE ME: tries = how many random sequences. More = stronger, slower (each try hits Postgres).
    @Property(tries = 60)
    void ledgerMatchesTheModel(@ForAll("transferLists") List<Transfer> transfers) {
        UUID[] ids = new UUID[PEOPLE]; // Fresh accounts every try, so tries never affect each other.
        long[] model = new long[PEOPLE]; // The model bank: plain numbers in memory.
        for (int i = 0; i < PEOPLE; i++) {
            ids[i] = accounts.open("prop", "CUSTOMER", START).id();
            model[i] = START;
        }
        for (Transfer t : transfers) {
            PaymentOutcome out = payments.payOnUs("prop-" + UUID.randomUUID(),
                    new PaymentRequest("ON_US", ids[t.from()], ids[t.to()], t.amount()));
            boolean modelSaysOk = model[t.from()] >= t.amount(); // The model's rule: enough money?
            assertThat(out.payment().state()).as("payment %s", t)
                    .isEqualTo(modelSaysOk ? PaymentState.POSTED : PaymentState.FAILED);
            if (modelSaysOk) { // Apply it to the model too.
                model[t.from()] -= t.amount();
                model[t.to()] += t.amount();
            }
        }
        long total = 0;
        for (int i = 0; i < PEOPLE; i++) {
            long real = accounts.find(ids[i]).orElseThrow().balancePaise();
            assertThat(real).as("account %d", i).isEqualTo(model[i]); // Ledger == model.
            total += real;
        }
        assertThat(total).isEqualTo(PEOPLE * START); // Money is moved, never created or lost.
    }
}
