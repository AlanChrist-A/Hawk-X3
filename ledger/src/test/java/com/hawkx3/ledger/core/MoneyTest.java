/*
 * MoneyTest.java - checks the Money rules (H3) in pure Java, no database.
 *
 * What it proves: money is whole paise and always above zero, and adding cannot overflow silently.
 */
package com.hawkx3.ledger.core;

import org.junit.jupiter.api.Test; // Marks a test method.

import static org.assertj.core.api.Assertions.assertThat; // Readable checks: assertThat(x).isEqualTo(y).
import static org.assertj.core.api.Assertions.assertThatThrownBy; // Checks that code throws an error.

class MoneyTest {

    @Test
    void storesWholePaise() {
        Money m = Money.ofPaise(12_550); // Rs 125.50.
        assertThat(m.paise()).isEqualTo(12_550L); // Stored exactly, no decimals involved.
        assertThat(m.toString()).isEqualTo("Rs 125.50"); // Shown in rupees for humans.
    }

    @Test
    void rejectsZero() {
        assertThatThrownBy(() -> Money.ofPaise(0)) // A zero payment makes no sense in a ledger.
                .isInstanceOf(IllegalArgumentException.class)
                // And it must fail for the right reason.
                .hasMessageContaining("H3");
    }

    @Test
    void rejectsNegative() {
        assertThatThrownBy(() -> Money.ofPaise(-1)) // Direction is shown by debit/credit, never by a minus sign.
                .isInstanceOf(IllegalArgumentException.class)
                // And it must fail for the right reason.
                .hasMessageContaining("H3");
    }

    @Test
    void addsExactly() {
        assertThat(Money.ofPaise(10).plus(Money.ofPaise(5))).isEqualTo(Money.ofPaise(15)); // 10 + 5 = 15 paise.
    }

    @Test
    void refusesToOverflow() {
        Money huge = Money.ofPaise(Long.MAX_VALUE); // The biggest value a long can hold.
        assertThatThrownBy(() -> huge.plus(Money.ofPaise(1))) // Plain + would wrap around to a negative number.
                .isInstanceOf(ArithmeticException.class);
    }
}
