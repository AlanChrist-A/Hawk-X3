/*
 * TestcontainersConfiguration.java - gives every test a real, throwaway Postgres AND a real UPI switch.
 *
 * What this file does:
 *   1. Starts Postgres 16.16 on a private Docker network, with two logins:
 *      - the APP login (hawk_ledger, least privilege, created by migration V3), used by Spring's
 *        normal datasource, so services and API tests run with the real app's limited rights;
 *      - the OWNER login (the container's admin), used by Flyway and by OwnerDb for "attack" tests.
 *   2. Creates the switch's own login and database (switch_sim), like db/init/03-switch-db.sql.
 *   3. Builds the Python switch from src/hawk/switch/Dockerfile and starts it on the same
 *      network. The switch delivers inward payments back to THIS test app through
 *      host.docker.internal (Docker's name for "the computer running the tests").
 * Why a real switch (Phase 3 decision): the "money matches the switch's truth" checks must use
 *   the real switch code, not a Java imitation that could drift away from it.
 * Who uses it: test classes annotated with @LedgerSpringTest.
 * Needs: Docker Desktop running. The first run builds the switch image (about a minute).
 * Safe to change: image tags, but keep them equal to versions.env and the Dockerfile.
 */
package com.hawkx3.ledger;

import org.springframework.boot.test.context.TestConfiguration; // Marks extra beans used only in tests.
import org.springframework.context.ApplicationContextInitializer; // Runs before the app context is built.
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.core.env.MapPropertySource; // A set of properties from a plain Map.
import org.springframework.context.annotation.Bean; // Marks a method that creates a Spring-managed object.
import org.springframework.jdbc.core.simple.JdbcClient; // Runs SQL.
import org.springframework.jdbc.datasource.DataSourceTransactionManager; // BEGIN/COMMIT for one DataSource.
import org.springframework.jdbc.datasource.DriverManagerDataSource; // A simple, non-pooled connection factory.
import org.springframework.test.context.DynamicPropertyRegistrar; // Sets Spring properties from values known only at runtime.
import org.springframework.transaction.support.TransactionTemplate; // Runs a block inside a transaction.
import org.testcontainers.containers.GenericContainer; // Any Docker container.
import org.testcontainers.containers.Network; // A private Docker network shared by our containers.
import org.testcontainers.containers.wait.strategy.Wait; // "Wait until the container is ready".
import org.testcontainers.images.builder.ImageFromDockerfile; // Builds an image from a Dockerfile during the test.
import org.testcontainers.postgresql.PostgreSQLContainer; // Testcontainers' Postgres container.
import org.testcontainers.utility.DockerImageName; // A parsed Docker image name.

import java.io.IOException;
import java.net.ServerSocket; // Used once to find a free port.
import java.nio.file.Path;
import java.util.Map;

@TestConfiguration(proxyBeanMethods = false) // Test-only configuration; no proxy tricks needed.
public class TestcontainersConfiguration {

    /** SQL access as the table OWNER, kept separate from the app's own (limited) datasource. */
    public record OwnerDb(JdbcClient sql, TransactionTemplate tx) {}

    /**
     * The port the test app listens on. Fixed BEFORE anything starts, because the switch
     * container must know where to deliver inward payments when it starts.
     */
    public static final int LEDGER_PORT = freePort();

    /** CAREFUL: test-only password for the switch login (same as db/init/03-switch-db.sql). */
    private static final String SWITCH_PASSWORD = "switch_local_only";

    // Spring makes this object once and shares it.
    @Bean
    Network network() {
        return Network.newNetwork(); // Containers on it reach each other by alias (e.g. "postgres").
    }

    @Bean // Spring creates one container per test context and starts it automatically.
    PostgreSQLContainer postgresContainer(Network network) {
        // CHANGE ME together with versions.env: same Postgres version as the real stack.
        return new PostgreSQLContainer(DockerImageName.parse("postgres:16.16"))
                // Both containers are in one private network, so they can find each other by name.
                .withNetwork(network)
                .withNetworkAliases("postgres"); // The switch connects to postgres:5432.
    }

    /** The real Python UPI switch, built from the repository's Dockerfile. */
    @Bean
    GenericContainer<?> switchContainer(PostgreSQLContainer pg, Network network) {
        pg.start(); // Make sure Postgres runs first (does nothing if it already does).
        createSwitchDatabase(pg); // The switch's own login and database.
        Path src = Path.of("..", "src").toAbsolutePath().normalize(); // Tests run inside ledger/, so ../src is the Python code.
        var image = new ImageFromDockerfile("hawk-switch-test", false) // false = keep the image, so later runs reuse Docker's cache.
                .withFileFromPath("hawk/__init__.py", src.resolve("hawk/__init__.py"))
                .withFileFromPath("hawk/switch", src.resolve("hawk/switch"))
                .withDockerfilePath("hawk/switch/Dockerfile");
        return new GenericContainer<>(image)
                .withNetwork(network)
                .withEnv("SWITCH_DB_DSN", "postgresql://hawk_switch:" + SWITCH_PASSWORD + "@postgres:5432/switch_sim")
                .withEnv("LEDGER_URL", "http://host.docker.internal:" + LEDGER_PORT) // Back to this test app.
                .withExtraHost("host.docker.internal", "host-gateway") // Makes that name work on Linux CI too.
                .withExposedPorts(8090)
                // Go on only when it really answers.
                .waitingFor(Wait.forHttp("/healthz").forPort(8090));
    }

    /** Creates the switch login and database once, as the owner. Mirrors db/init/03-switch-db.sql. */
    private static void createSwitchDatabase(PostgreSQLContainer pg) {
        JdbcClient owner = JdbcClient.create(new DriverManagerDataSource(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword()));
        boolean exists = owner.sql("SELECT count(*) FROM pg_database WHERE datname = 'switch_sim'").query(Long.class).single() > 0;
        if (exists) return; // Already done (Spring may build a second context on the same container).
        owner.sql("CREATE ROLE hawk_switch LOGIN PASSWORD '" + SWITCH_PASSWORD + "'").update();
        owner.sql("CREATE DATABASE switch_sim OWNER hawk_switch").update(); // CREATE DATABASE cannot run in a transaction; JdbcClient autocommits.
        owner.sql("REVOKE CONNECT ON DATABASE switch_sim FROM PUBLIC").update(); // The ledger login cannot open it.
    }

    /**
     * Points Spring at the containers. Their ports are random, so these values only exist
     * after they start. The app username/password stay as in application.yaml.
     */
    @Bean
    DynamicPropertyRegistrar testProperties(PostgreSQLContainer pg, GenericContainer<?> switchContainer) {
        return registry -> {
            registry.add("spring.datasource.url", pg::getJdbcUrl); // The app (hawk_ledger) connects here.
            registry.add("spring.flyway.user", pg::getUsername); // Flyway runs migrations as the owner...
            registry.add("spring.flyway.password", pg::getPassword); // ...with the owner's password.
            registry.add("hawk.switch.base-url",
                    () -> "http://" + switchContainer.getHost() + ":" + switchContainer.getMappedPort(8090));
        };
    }

    /**
     * Sets server.port to LEDGER_PORT BEFORE Spring builds anything.
     * Why not in testProperties() above: the web server starts before ordinary beans are
     * created, so a port set there arrives too late (found in our first Phase 3 run: the
     * test app listened on 8080 instead). Used by @LedgerSpringTest.
     */
    public static class PortInitializer implements ApplicationContextInitializer<ConfigurableApplicationContext> {
        @Override
        public void initialize(ConfigurableApplicationContext ctx) {
            ctx.getEnvironment().getPropertySources()
                    .addFirst(new MapPropertySource("hawkTestPort", Map.of("server.port", LEDGER_PORT))); // addFirst = highest priority.
        }
    }

    /** Owner access for tests that attack the database directly. Not a DataSource bean, so Spring's own datasource is unchanged. */
    @Bean
    OwnerDb ownerDb(PostgreSQLContainer pg) {
        var ds = new DriverManagerDataSource(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword()); // Owner login.
        return new OwnerDb(JdbcClient.create(ds), new TransactionTemplate(new DataSourceTransactionManager(ds)));
    }

    /** Asks the operating system for a free port, then releases it for the app to use. */
    private static int freePort() {
        try (ServerSocket s = new ServerSocket(0)) { // Port 0 = "any free port".
            return s.getLocalPort();
        } catch (IOException e) {
            throw new IllegalStateException("no free port", e);
        }
    }
}
