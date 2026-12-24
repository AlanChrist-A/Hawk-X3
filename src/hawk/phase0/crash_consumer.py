"""crash_consumer.py - a small Kafka consumer that can be killed and restarted safely.

What this file does:
    Reads Debezium's change events for the Phase 0 test table from Kafka and saves
    each row into a local SQLite file (the "sink" = where results land).
Why it exists:
    Phase 0 must prove that killing a consumer mid-stream loses no rows. This is the
    consumer that crash_test.py kills and restarts.
Who uses it:
    crash_test.py starts it as a separate process: python -m hawk.phase0.crash_consumer
What it uses:
    confluent-kafka (Kafka client) and sqlite3 (built into Python).
Safe to change:
    The CHANGE ME values. Keep the "save rows first, then commit the Kafka offset" order.

Key idea (at-least-once + idempotent):
    1. Save a batch of rows to SQLite and commit SQLite.
    2. THEN tell Kafka "I have finished up to here" (commit the offset).
    If we crash between 1 and 2, Kafka sends that batch again after restart.
    That is a duplicate, not a loss. SQLite's PRIMARY KEY + INSERT OR IGNORE drops
    the duplicate, so the final result is still correct. This is "idempotent" =
    doing the same thing twice has the same effect as doing it once.
"""

import argparse  # Reads command-line options like --run-id.
import json  # Turns Kafka message bytes (JSON text) into Python dicts.
import sqlite3  # Built-in small database used as our sink.
import sys  # Used to print errors to stderr and exit with a code.
import time  # Used for idle timing and optional pauses.

from confluent_kafka import Consumer, KafkaError  # Kafka client and its error codes.

# Kafka topic Debezium writes to: <topic.prefix>.<schema>.<table>.
TOPIC = "phase0.public.phase0_events"


# The place where received events are stored: a small SQLite file.
def open_sink(path: str) -> sqlite3.Connection:
    """Open (or create) the SQLite sink and make sure its tables exist."""
    db = sqlite3.connect(path)  # Opens the file, creating it if missing.
    db.execute("PRAGMA journal_mode=WAL")  # WAL mode lets crash_test.py read counts while we write.
    # One row per Postgres row. PRIMARY KEY on id is what makes duplicates harmless.
    db.execute(
        "CREATE TABLE IF NOT EXISTS received ("
        " id INTEGER PRIMARY KEY,"  # Postgres row ID; a second copy of the same ID is ignored.
        " run_id TEXT NOT NULL,"  # Which test run the row belongs to.
        " amount_paise INTEGER NOT NULL)"  # Money in whole paise, copied from Postgres.
    )
    # A tiny counter table: how many matching messages arrived in total, duplicates included.
    db.execute("CREATE TABLE IF NOT EXISTS stats (k TEXT PRIMARY KEY, v INTEGER NOT NULL)")
    db.execute("INSERT OR IGNORE INTO stats (k, v) VALUES ('deliveries', 0)")  # Start at 0 the first time.
    db.commit()  # Save the setup.
    return db  # Hand the open connection back to the caller.


# Reads events from Kafka and saves them until it is told to stop.
def main() -> int:
    """Consume until Kafka has been quiet for --idle-exit seconds, then exit cleanly."""
    parser = argparse.ArgumentParser(description="Phase 0 crash-test consumer")
    parser.add_argument("--run-id", required=True)  # Only rows from this test run are counted.
    parser.add_argument("--sink", required=True)  # Path of the SQLite file to write.
    parser.add_argument("--bootstrap", default="127.0.0.1:29092")  # Kafka's HOST door from compose.yaml.
    parser.add_argument("--group", default="phase0-crash-test")  # Consumer group = Kafka remembers our position by this name.
    # CHANGE ME: rows saved per batch. Bigger = faster but more duplicates after a crash.
    parser.add_argument("--batch", type=int, default=500)
    # CHANGE ME: exit after this many quiet seconds. Too low = might exit before Debezium catches up.
    parser.add_argument("--idle-exit", type=float, default=15.0)
    # Test helper: sleep after each batch so the test has time to kill us mid-stream. 0 = full speed.
    parser.add_argument("--pause-after-batch", type=float, default=0.0)
    args = parser.parse_args()  # Read the options given on the command line.

    db = open_sink(args.sink)  # Open our results file.
    consumer = Consumer(  # Create the Kafka consumer.
        {
            "bootstrap.servers": args.bootstrap,  # Where Kafka is.
            "group.id": args.group,  # Our group name; Kafka stores our committed offset under it.
            "auto.offset.reset": "earliest",  # First time ever: start from the oldest message, not the newest.
            # CAREFUL: auto-commit is OFF. We commit by hand only AFTER rows are safely saved.
            # With auto-commit on, Kafka could mark messages done before we saved them = lost rows.
            "enable.auto.commit": False,
            # Session timeout = how long Kafka waits before deciding a silent consumer is dead.
            # A killed consumer keeps "owning" its partition until this runs out, so a restart
            # must wait this long before it receives anything (found in our first test run).
            # CHANGE ME: lower = faster takeover after a crash, but slow networks may cause false "dead" calls.
            "session.timeout.ms": 10_000,
        }
    )

    assigned_at = None  # When Kafka handed us a partition; None = not yet.

    # Kafka tells us which partitions we may read.
    def on_assign(_consumer, partitions) -> None:
        """Kafka calls this when it gives us partitions to read."""
        nonlocal assigned_at, last_message_at  # Update the outer variables.
        assigned_at = last_message_at = time.monotonic()  # Start the idle clock only from now.
        print(f"Assigned partitions: {[p.partition for p in partitions]}", flush=True)

    # CAREFUL: count idle time only AFTER assignment. Our first run counted it while waiting
    # for the dead consumer's session to expire, so the restart quit before reading anything.
    consumer.subscribe([TOPIC], on_assign=on_assign)  # Ask Kafka for messages from our topic.

    pending = 0  # Messages read since the last commit.
    last_message_at = time.monotonic()  # When we last received anything (monotonic = never jumps back).

    # CAREFUL: first save the data, then tell Kafka "done". The other way round loses events in a crash.
    def flush() -> None:
        """Commit SQLite first, then Kafka. This order is the whole point of the test."""
        nonlocal pending  # We change the outer 'pending' variable.
        db.commit()  # CAREFUL: step 1, rows are now on disk.
        consumer.commit(asynchronous=False)  # CAREFUL: step 2, tell Kafka we are done up to here; wait for its OK.
        pending = 0  # Start counting a new batch.
        if args.pause_after_batch:  # Test helper only.
            time.sleep(args.pause_after_batch)  # Slow down so the test can kill us halfway.

    try:
        while True:  # Keep reading until we decide to stop.
            msg = consumer.poll(1.0)  # Wait up to 1 second for the next message.
            if msg is None:  # Nothing arrived in that second.
                if pending:  # Some rows are read but not committed yet.
                    flush()  # Save them now instead of waiting for a full batch.
                if assigned_at is not None and time.monotonic() - last_message_at > args.idle_exit:  # Assigned AND quiet too long.
                    break  # Assume we have caught up, and stop.
                continue  # Otherwise keep waiting.
            if msg.error():  # Kafka reported a problem instead of a message.
                # "Nothing new" is not an error.
                if msg.error().code() in (KafkaError._PARTITION_EOF, KafkaError.UNKNOWN_TOPIC_OR_PART):
                    continue  # Harmless: end of partition, or topic not created yet.
                raise RuntimeError(str(msg.error()))  # Anything else is a real failure.
            last_message_at = time.monotonic()  # Remember that data is still flowing.
            if msg.value() is None:  # An empty "tombstone" message has no row.
                continue  # Skip it.
            event = json.loads(msg.value())  # Debezium event: {"before", "after", "op", "source", ...}.
            row = event.get("after")  # "after" = the row as it looks after the change.
            # op "c" = create (new insert), "r" = read (row sent during Debezium's first snapshot).
            if row and event.get("op") in ("c", "r") and row["run_id"] == args.run_id:
                db.execute(  # Save the row; a duplicate ID is silently ignored.
                    "INSERT OR IGNORE INTO received (id, run_id, amount_paise) VALUES (?, ?, ?)",
                    (row["id"], row["run_id"], row["amount_paise"]),
                )
                # Count every delivery, duplicates included, in the SAME SQLite transaction.
                db.execute("UPDATE stats SET v = v + 1 WHERE k = 'deliveries'")
            pending += 1  # One more message handled in this batch.
            if pending >= args.batch:  # Batch is full.
                flush()  # Commit SQLite, then Kafka.
    finally:
        consumer.close()  # Leave the consumer group cleanly (only runs if we were NOT killed).
        db.close()  # Close the SQLite file.
    return 0  # Exit code 0 = finished normally.


if __name__ == "__main__":  # Runs only when started as a program, not when imported.
    sys.exit(main())  # Run, and pass the exit code to the operating system.
