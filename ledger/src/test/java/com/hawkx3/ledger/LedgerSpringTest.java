/*
 * LedgerSpringTest.java - one shared annotation for every test that needs Spring + Postgres + the switch.
 *
 * Why it exists: Spring caches one application context per unique test setup. If every
 *   test class uses exactly this annotation, they all share ONE context, ONE Postgres and
 *   ONE switch container, instead of starting new containers per class (slow, more RAM).
 * Phase 3 settings for tests:
 *   - DEFINED_PORT: the app really listens (on TestcontainersConfiguration.LEDGER_PORT), so the
 *     switch container can deliver inward payments to it.
 *   - crash points ON, so tests can "crash" the app at any point of the crash map.
 *   - the recovery timer OFF: tests call RecoveryWorker.runOnce() themselves, at known moments.
 *   - short timeouts and windows, so recovery tests take seconds, not minutes.
 * Safe to change: add things here only if every database test should get them.
 */
package com.hawkx3.ledger;

import org.springframework.boot.test.context.SpringBootTest; // Start the full app for the test.
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc; // Provide MockMvc for API tests.
import org.springframework.context.annotation.Import; // Pull in the Testcontainers setup.
import org.springframework.test.context.ContextConfiguration; // Extra start-up hooks for the test context.

import java.lang.annotation.ElementType; // Where an annotation may be placed.
import java.lang.annotation.Retention; // How long an annotation is kept.
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;

@Target(ElementType.TYPE) // Goes on test classes.
@Retention(RetentionPolicy.RUNTIME) // Spring must see it while tests run.
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT, properties = {
        "hawk.crash-points.enabled=true", // Tests may arm crash points.
        "hawk.recovery.enabled=false", // No timer: tests run recovery by hand.
        "hawk.switch.read-timeout=1s", // CHANGE ME: switch "silent" faults in tests last 2 s, longer than this.
        "hawk.recovery.first-check-after=0s", // Recovery may look at a PENDING payment at once.
        "hawk.recovery.void-after=2s", // Short safe window, so VOID tests are quick.
        "hawk.recovery.backoff-base=100ms", // Quick re-checks...
        "hawk.recovery.backoff-max=500ms" // ...never more than half a second apart.
})
@AutoConfigureMockMvc // A MockMvc bean for calling the HTTP API without a real port.
@Import(TestcontainersConfiguration.class) // The throwaway Postgres and switch.
@ContextConfiguration(initializers = TestcontainersConfiguration.PortInitializer.class) // Fixed port, set before the web server starts.
public @interface LedgerSpringTest {}
