# Interview pack

Each answer is short enough to say in about 60 seconds. Read it, then say it in your own words. If you cannot, open the file named under it.

## Money

**Why double-entry, and what guarantees debits equal credits?**
Every movement is written twice: where money came from and where it went. One wrong line then shows up as an imbalance. The guarantee is in the database, not in my code: a trigger checks each journal when the transaction commits. Even someone typing SQL by hand cannot save an unbalanced journal.
*Decision 0002, `V2__ledger_guards.sql`*

**Why is a customer's deposit a liability?**
Because it is not the bank's money. The bank owes it back. So a deposit raises what the bank holds (an asset) and what it owes (a liability) by the same amount.

**What is the hot account problem?**
Every outside payment touches the same clearing account. If each one locks that account's balance row, all payments queue behind each other. I do not keep a running balance for system accounts; it is the sum of their entries when somebody asks.
*ARCHITECTURE 4.4*

## Concurrency and failures

**How does a deadlock happen, and how did you stop it?**
A pays B while B pays A. Each locks its own sender and waits for the other. I always lock the account with the smaller id first, so nobody can wait in a circle. The chaos test fires opposite transfers from 16 threads: no deadlocks.

**What if the same payment arrives 100 times?**
The client sends an Idempotency-Key. The key is saved in the same transaction as the payment, so 100 copies make one payment and 99 identical answers.
*Decision 0004*

**The network does not answer. Did the money move?**
Unknown, so I must not guess. The payment stays PENDING, and a recovery worker asks the network until it knows. If the network never saw it, I void it first, and only then give the money back. Otherwise a late success would lose money.
*Decision 0005*

## Events and data

**Why outbox plus Debezium instead of writing to Kafka?**
Two systems cannot commit together. If I write to Postgres and then to Kafka, a crash between the two loses the event. So I write the event into a Postgres table in the same transaction, and Debezium copies it to Kafka from the database log.
*Decision 0006*

**At-least-once or exactly-once?**
Delivery is at least once: after a crash, Kafka can get an event twice. The effect is exactly once, because every reader removes duplicates by event id.

**What if Debezium is down for a day?**
Nothing is lost. Postgres keeps the log until Debezium has read it. The danger is the disk filling up, so there is a cap and a lag number to watch.

**How does Spark avoid double-counting after a retry?**
Bronze marks each batch, so a repeated batch is skipped. Silver merges by event id, so an existing row is not added again. Gold rebuilds whole days instead of adding to them. I killed Spark at five points, and gold matched the ledger every time.
*Decisions 0009 and 0010*

**What does three-way reconciliation catch?**
It compares my ledger, the network's log and the settlement file. Two agreeing against one tells me who is wrong. There are eight kinds of break, such as a missing line, a wrong amount or a duplicate.
*Decision 0007*

## Risk

**How did you prevent leakage in graph features?**
A graph taken at 10:00 may be used only from 10:05, when it would really be ready. One function decides this, and a test checks every row. I also change everything in the test period and check that the trained model stays exactly the same.
*Decision 0011*

**Why not block a payment before it posts?**
Then every payment waits for a model, and a broken model stops the bank. I score afterwards and block the account's next payments. The cost is that the first stolen payment can get through.

**Does your model work on real fraud?**
I do not know, and I cannot claim it. I wrote the attacks. What I can show is a fair method.

## Scale and limits

**What changes at real bank scale?**
Split accounts across databases, run several copies of Kafka, use a real settlement calendar, add login and hardware-kept keys, keep risk histories in a feature store, and have two people approve adjustments. The rules about money stay the same.
*ARCHITECTURE 17*

**What are you least proud of?**
See "Known limitations" in the README. Pick one and say what you would do next.
