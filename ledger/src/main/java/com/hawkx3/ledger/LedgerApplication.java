/*
 * LedgerApplication.java - the starting point of the Ledger Service.
 *
 * What this file does: starts Spring Boot, which then connects to Postgres and runs
 *   the Flyway migrations in src/main/resources/db/migration.
 * Why it exists: every Spring Boot app needs one main class.
 *   @EnableScheduling turns on timers such as the recovery worker (service/RecoveryWorker).
 * Safe to change: rarely needed.
 */
package com.hawkx3.ledger; // The Java "folder" this class belongs to.

import org.springframework.boot.SpringApplication; // Starts the app.
import org.springframework.boot.autoconfigure.SpringBootApplication; // Turns on Spring Boot's automatic setup.
import org.springframework.scheduling.annotation.EnableScheduling; // Lets @Scheduled methods run on a timer.

import java.util.TimeZone; // Java's default time zone setting.

@SpringBootApplication // Scan this package for components and auto-configure the database, Flyway, etc.
@EnableScheduling // Needed for the recovery worker's timer.
// The class Java starts. Spring scans this package, finds the marked classes below it and connects them.
public class LedgerApplication {

    public static void main(String[] args) { // Java always starts a program from main().
        // CAREFUL: run in UTC. Windows names India's zone "Asia/Calcutta", which Postgres 16.16 refuses
        // at connect time. Tests get the same setting from <argLine> in pom.xml.
        TimeZone.setDefault(TimeZone.getTimeZone("UTC"));
        SpringApplication.run(LedgerApplication.class, args); // Boot Spring with this class as the root.
    }
}
