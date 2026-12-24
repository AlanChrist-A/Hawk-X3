# Learn Hawk X3 from zero

This guide explains the whole project in simple words, phase by phase, in the order it was built. You do not need to know banking, Kafka or Spark before you start.

Every phase has the same parts:

1. **The problem**: why this phase exists.
2. **Words to know**: the real terms, explained.
3. **What we built**: the files, and what each one does.
4. **How it works, step by step**: read this with the file open next to it.
5. **What went wrong**: real mistakes and how they were fixed. Interviewers like these.
6. **See it yourself**: a command to run.
7. **How to change it**: what is safe, and what breaks.
8. **Interview questions**: with short answers.

**Contents:** [How to study](#how-to-study) · [The project in 5 minutes](#the-project-in-5-minutes) · [Folder map](#folder-map) · [How to read the code](#how-to-read-the-code) · [Phase 0](#phase-0-can-the-tools-survive-a-crash) · [1](#phase-1-the-money-core) · [2](#phase-2-safe-payments-inside-the-bank) · [3](#phase-3-payments-to-other-banks) · [4](#phase-4-telling-everybody-what-happened) · [5](#phase-5-comparing-with-the-outside-world) · [6](#phase-6-the-judge-and-the-attacks) · [7](#phase-7-the-data-lake-bronze) · [8](#phase-8-silver-gold-and-changing-the-format) · [9](#phase-9-simulated-mules-and-simple-rules) · [10](#phase-10-the-lightgbm-model) · [11](#phase-11-graphs-and-the-neural-network) · [12](#phase-12-the-live-bank-and-the-control-room) · [13](#phase-13-one-run-on-aws) · [14](#phase-14-public-demo-and-load-test) · [After: security and the airport page](#after-the-phases-security-and-the-airport-page) · [Change recipes](#change-recipes) · [Interview practice](#interview-practice) · [Word list](#word-list)

---

## How to study

Do not read everything in one go. One phase per sitting is enough.

1. Read the phase here.
2. Open the files it names. Read the comment at the top of the file first, then the code.
3. Run the command under "See it yourself".
4. Change one `CHANGE ME` number, guess what will happen, run it again. Then put it back.
5. Close everything and explain the phase out loud in 60 seconds. If you get stuck, that is the part to read again.
6. Delete one small function and write it again without help. Each phase names a good one.

**Say this honestly in an interview:** the code was written with AI help. What counts is that you can explain why each part exists, what breaks without it, and how you would change it. Never claim a number that is not in this repository.

**If you only have one evening:** Phase 1, 2, 3 and 6. They are the heart of the project.

---

## The project in 5 minutes

Hawk X3 is a small pretend bank. It has customers, shops and payments like UPI. All money and people are invented.

The special thing: we break it on purpose. We kill programs in the middle of a payment, lose messages, send the same payment 100 times and damage files. Afterwards a separate program, `hawk prove`, checks if every paisa is still where it should be.

It answers four questions:

| Question | Who answers it |
|---|---|
| Did the money move exactly once? | The ledger (Java and Postgres) |
| Does everybody agree about it? | Reconciliation and `hawk prove` (Python) |
| What happened over time? | The data lake (Kafka, Spark, Iceberg) |
| Is somebody misusing an account? | The risk worker (LightGBM) |

**One payment, from start to end.** Alan pays Rs 500 to a coffee shop at another bank:

1. The app sends the payment to the **ledger**, with a unique key.
2. The ledger takes Rs 500 from Alan and saves the payment as `PENDING`, together in one step.
3. The ledger asks the **switch** (the pretend UPI network) to deliver the money.
4. The switch says yes. The payment becomes `POSTED`.
5. In the same step in which the money moved, Postgres also saved an **event**, a small note about what happened.
6. **Debezium** copies the note to **Kafka**.
7. The **risk worker** reads it and checks if the account behaves like a money mule.
8. **Spark** reads it too and saves it in the **data lake**.
9. In the evening the network sends a **settlement file**. **Reconciliation** compares it with our books.
10. **`hawk prove`** compares all of these places and says yes or no.

```text
 customer -> LEDGER (Java) <-> SWITCH (pretend UPI network)
                |                      |
             POSTGRES                  +--> settlement file --> RECONCILIATION
                |
             DEBEZIUM -> KAFKA -> RISK WORKER -> "block this account"
                           |
                           +----> SPARK -> BRONZE -> SILVER -> GOLD

 HAWK PROVE reads all of them and writes to none.
```

**Three ideas that come back in every phase:**

- **Never guess.** If we do not know whether the money moved, we say "pending" and find out.
- **Doing it twice must be harmless.** After a crash, things get repeated. So every step is built so that a repeat changes nothing.
- **Do not trust a test that has never failed.** We break the thing on purpose to see the test go red.

---

## Folder map

| Folder or file | What is inside | Phase |
|---|---|---|
| [ledger/](../ledger/) | The bank itself, in Java | 1 to 6 |
| `ledger/src/main/java/com/hawkx3/ledger/core/` | The pure rules: money, states, journals. No database, no web | 1, 3 |
| `.../service/` | The steps of a payment | 2, 3, 5 |
| `.../repository/` | All SQL | 2, 5 |
| `.../api/` | The web addresses | 2, 3, 5, 12 |
| `.../switchclient/` | The call to the network | 3 |
| `ledger/src/main/resources/db/migration/` | The database: tables and guards, V1 to V9 | 1 to 12 |
| [src/hawk/switch/](../src/hawk/switch/) | The pretend UPI network | 3, 5 |
| [src/hawk/recon/](../src/hawk/recon/) | Reconciliation | 5 |
| [src/hawk/prove/](../src/hawk/prove/) | The judge | 6, 7, 8 |
| [src/hawk/chaos/](../src/hawk/chaos/) | The attacks ("Break the Bank") | 6, 7, 8 |
| [src/hawk/lake/](../src/hawk/lake/) | Spark jobs: bronze, silver, gold | 7, 8 |
| [src/hawk/risk/](../src/hawk/risk/) | Simulator, rules, model, worker | 9 to 12 |
| [src/hawk/live/](../src/hawk/live/) | The Control API behind the page | 12 |
| [web/](../web/) | The page, in React | 12, 14 |
| `src/hawk/phase0`, `phase3`, `phase4`, `phase5` | Test programs of those phases | |
| [schemas/events/](../schemas/events/) | What an event must look like | 4 |
| [connect/](../connect/) | Debezium's settings | 0, 4 |
| [compose.yaml](../compose.yaml), [versions.env](../versions.env) | All containers and their exact versions | 0 |
| [tests/](../tests/), `ledger/src/test/` | The tests | all |
| [infra/aws/](../infra/aws/) | The short AWS run | 13 |
| [loadtest/](../loadtest/), [observe/](../observe/) | Load test, Prometheus and Grafana | 12, 14 |

Other documents: [ARCHITECTURE.md](ARCHITECTURE.md) is the design. [decisions/](decisions/) says why each big choice was made. `PHASE*_RESULTS.md` hold the measured numbers.

---

## How to read the code

**Comments.** Every file starts with a summary. Below that, comments say what a line does and why.

- `CHANGE ME` = a setting you may change safely.
- `CAREFUL` = changing this can lose money or break a promise. Understand it first.
- `H1` to `H12` = the twelve rules of the bank ([list](#the-12-rules)).

**Files without comments, or that must not be touched:**

| File | Why |
|---|---|
| `V1__...sql` to `V9__...sql` | They have comments, but **never edit them, not even a comment**. Flyway keeps a fingerprint (checksum) of each file it has run. If the file changes, the ledger refuses to start on an existing database. To change the database, add a new file: `V10__...sql` |
| `*.json` | JSON has no comments. The README next to it explains it |
| `uv.lock`, `package-lock.json`, `mvnw` | Written by tools |

**Java in one minute.** `record` = a small object that only holds values. `@Service` = Spring makes one object of this class at the start and hands it to whoever needs it (**dependency injection**). `Optional` = "maybe there is a value", so the code must think about "not found". `@Transactional` or `tx.execute` = everything inside is saved together or not at all.

**Python in one minute.** `@dataclass` = like a Java record. `with ... as x:` = open something and always close it again. `[a for a in list if ...]` = build a new list in one line.

**TypeScript and React in one minute.** A component is a function that returns what to draw. `useState` = a value that redraws the page when it changes. `useEffect` = do something after drawing, for example start a timer.

**Good reading order:**

1. `Money.java`, `PaymentState.java`, `JournalRecipe.java`
2. `V1__ledger_core.sql`, `V2__ledger_guards.sql`
3. `PaymentService.java`, then `OutwardPaymentService.java`
4. `RecoveryDecision.java`, `RecoveryWorker.java`
5. `classify.py`, then `checks.py`
6. `scenarios.py`
7. `bronze_job.py`, `silver_gold.py`
8. `features.py`, `rules.py`, `model.py`, `worker.py`
9. `app.py`, `bank.py`, then the page: `App.tsx`, `feed.ts`, `sim.ts`

---

## Phase 0: Can the tools survive a crash?

### The problem

Before building a bank, we wanted to know two things. Do all these tools run together on one laptop? And if a program dies while it reads messages, do we lose data?

### Words to know

| Word | Meaning |
|---|---|
| Docker container | A program packed with everything it needs. `compose.yaml` starts several together |
| Postgres | The database |
| WAL (write-ahead log) | Postgres writes every change into this log first. After a crash it can rebuild from it |
| CDC (change data capture) | Reading the changes of a database from its log, instead of asking the tables again and again |
| Debezium | The program that does CDC. It runs inside **Kafka Connect** |
| Replication slot | A bookmark in the WAL. Postgres keeps everything after it until Debezium has read it |
| Kafka | A message log. Programs write to a **topic**, others read from it at their own speed |
| Partition | A topic is split into parts. Order is only guaranteed inside one partition |
| Offset | The number of a message in a partition. A reader saves (**commits**) the offset it has finished |
| Consumer group | Readers that share the work and one saved position |
| Iceberg | A table format on top of normal files, with versions (**snapshots**) |

### What we built

| File | What it does |
|---|---|
| [compose.yaml](../compose.yaml) | Starts Postgres, Kafka, Debezium. Memory caps for each |
| [crash_consumer.py](../src/hawk/phase0/crash_consumer.py) | Reads events and saves them in a small SQLite file |
| [crash_test.py](../src/hawk/phase0/crash_test.py) | Writes 10,000 rows, kills the reader half-way, starts it again, compares |
| [iceberg_smoke.py](../src/hawk/phase0/iceberg_smoke.py) | Checks that Spark can write and read an Iceberg table |

### How it works, step by step

1. The test puts 10,000 rows into Postgres.
2. Debezium reads them from the WAL and sends them to Kafka.
3. The reader takes a batch, **saves it to SQLite first**, and only then tells Kafka "I am done up to here".
4. At 5,000 rows the test kills the reader hard. No goodbye, no cleanup.
5. A new reader starts and continues from the last saved position.
6. The test compares: the same number of rows and the same amount of money on both sides.

**The most important line of the phase is the order in step 3.**

| Order | Crash in between | Result |
|---|---|---|
| Save, then commit the offset | The batch is saved but Kafka does not know | We get it again. The primary key throws the copy away. Fine |
| Commit the offset, then save | Kafka thinks we have it, but we do not | **Lost for ever** |

### What went wrong

The first run said 5,000 rows were missing. They were not. After the hard kill, Kafka waited 45 seconds before it gave the partition to the new reader (the **session timeout**). The new reader waited only 15 seconds, saw nothing and stopped. Fix: start the idle clock only after Kafka has given us a partition.

**Lesson:** "no data yet" and "no more data" look the same. Know which one you have.

### See it yourself

```powershell
docker compose --env-file versions.env --profile core up -d
uv run python -m hawk.phase0.crash_test
```

Measured: 10,000 of 10,000 rows, 2,509,499,942 paise on both sides, about 1.2 GB of memory for the core tools.

### How to change it

`--rows`, `--kill-at` and the batch size are free to change. Do not swap the two lines in `flush()`.

### Interview questions

- **What is at-least-once delivery?** After a crash a message can come twice, but it never disappears. The reader must be able to ignore copies.
- **Why CDC instead of asking the table every second?** Asking misses rows that change twice between two questions, misses deletes, and loads the database. The log has everything, in order.
- **What happens to Postgres if Debezium is off for days?** The slot keeps the WAL, and the disk fills. We cap it with `max_slot_wal_keep_size`. Past the cap the slot is lost and we would need a new full copy.

---

## Phase 1: The money core

### The problem

Money must never appear or vanish. A bug in the program, or a person typing SQL by hand, must not be able to break this.

### Words to know

| Word | Meaning |
|---|---|
| Paise | We count in whole paise (`long`). Never in decimals: `0.1 + 0.2` is not exactly `0.3` for a computer |
| Double-entry | Every movement is written twice: where the money left (**debit**) and where it went (**credit**) |
| Journal | The group of lines that belong to one event. Its debits and credits must be equal |
| Liability | Money the bank owes. A customer's balance is a liability: it is the customer's money, not the bank's |
| Append-only | You may add lines, never change or delete them. A mistake is fixed by a new line |
| Trigger | A small function inside Postgres that runs by itself when a row changes |
| Deferred constraint trigger | A check that waits until the end of the transaction (`COMMIT`) |
| Migration | A numbered SQL file that builds or changes the database. **Flyway** runs each one once |

**Debit and credit without fear.** For a customer account: credit = balance goes up, debit = balance goes down. For the bank's own cash (account 1000) it is the other way round. Side = which column; the account type decides what that means.

### What we built

| File | What it does |
|---|---|
| [Money.java](../ledger/src/main/java/com/hawkx3/ledger/core/Money.java) | An amount in paise: always above zero, and an error instead of a silent overflow |
| [PaymentState.java](../ledger/src/main/java/com/hawkx3/ledger/core/PaymentState.java) | Which state may follow which |
| [JournalRecipe.java](../ledger/src/main/java/com/hawkx3/ledger/core/JournalRecipe.java) | For each kind of event: which account is debited, which is credited |
| [SystemAccount.java](../ledger/src/main/java/com/hawkx3/ledger/core/SystemAccount.java) | The bank's own accounts |
| [V1__ledger_core.sql](../ledger/src/main/resources/db/migration/V1__ledger_core.sql) | Tables: `accounts`, `account_balances`, `journals`, `ledger_entries` |
| [V2__ledger_guards.sql](../ledger/src/main/resources/db/migration/V2__ledger_guards.sql) | The guards |

**The accounts:**

| Code | Name | In simple words |
|---|---|---|
| 1000 | RBI settlement | The bank's own money at the central bank |
| 1200 | Inward receivable | Other banks owe us this |
| 1900 | Suspense | "We do not know yet whose this is" |
| 2000 / 2100 | Customers / shops | Money we owe them |
| 2200 | Outward clearing | Taken from customers, owed to the network |
| 4100 / 5100 | Recon gain / loss | Differences that were written off |

**The recipes:**

| Event | Debit | Credit |
|---|---|---|
| Opening deposit | 1000 | Customer |
| Payment inside the bank | Sender | Receiver |
| Payment to another bank | Sender | 2200 |
| That payment comes back | 2200 | Sender |
| Payment from another bank | 1200 | Receiver |
| Refund inside the bank | Shop | Customer |
| Settlement | 2200 | 1200, and 1000 for the difference |

### How it works, step by step

When somebody inserts a ledger line:

1. `hawk_apply_entry()` runs **before** the line is saved. It adds the amount to the balance, gives the line the next number of this account (`account_seq`) and writes the balance after it. Whatever the caller wrote into those fields is overwritten.
2. If the balance would go below zero, `CHECK (balance_paise >= 0)` stops everything.
3. `hawk_guard_balance()` refuses every direct change of a balance. Only step 1 may do it.
4. `hawk_reject_change()` refuses every `UPDATE`, `DELETE` and `TRUNCATE` on lines and journals.
5. At `COMMIT`, `hawk_check_journal_balanced()` adds up the journal. Debits not equal to credits: nothing is saved.

**Why wait until COMMIT?** A journal has two lines. After the first line it is always unbalanced. Checking earlier would refuse every journal.

**Why in the database and not only in Java?** Java code can have a bug, there can be a second program, or somebody can type SQL. All of them have to go through Postgres.

### What went wrong

- We removed the guards to see the tests fail, and they still **passed**. Maven had kept an old copy of the file. After `clean`, all 14 database tests failed as they should.
- Windows calls India's time zone `Asia/Calcutta`, and this Postgres did not know that name. The ledger now runs in UTC everywhere.

### See it yourself

```powershell
cd ledger
.\mvnw.cmd test "-Dtest=LedgerGuardsTest,MoneyTest,JournalRecipeTest"
```

Open [LedgerGuardsTest.java](../ledger/src/test/java/com/hawkx3/ledger/db/LedgerGuardsTest.java) next to it: every test is an attack with plain SQL.

### How to change it

- **A new kind of money movement:** add a method to `JournalRecipe`, a test in `JournalRecipeTest`, and tell the judge about it (`p09` or `p10` in `checks.py`), otherwise `hawk prove` fails. That is on purpose.
- **A new system account:** `SystemAccount.java` plus a new migration.
- **Small rewrite for practice:** `Money.java`.

### Interview questions

- **Why is a deposit a liability?** The bank has to give it back. The bank's cash goes up (asset) and its debt to the customer goes up (liability), by the same amount.
- **Why integers and not decimals?** Floating-point numbers cannot store most decimal fractions exactly. Small errors add up. Whole paise are exact.
- **How do you correct a mistake if nothing can be edited?** With a new journal that does the opposite. The history then shows both the mistake and the correction.
- **What is a hot account?** One row that every payment must lock, so all payments wait in one line. Our system accounts (1000, 1200, 2200) keep no running balance. It is added up when somebody asks.

---

## Phase 2: Safe payments inside the bank

### The problem

Two dangers. The phone sends the same payment twice because the network was slow: the customer must not pay twice. And many people pay at the same moment: nobody may spend money they do not have, and payments must not block each other for ever.

### Words to know

| Word | Meaning |
|---|---|
| On-us | Sender and receiver are both in our bank |
| Transaction | A group of changes that is saved completely or not at all |
| Idempotency | Doing it again changes nothing |
| Idempotency-Key | A unique code the app sends with each payment. A retry uses the same code |
| Race condition | The result depends on who is faster |
| Row lock (`FOR UPDATE`) | "I am working with this row, everybody else please wait" |
| Deadlock | Two transactions each hold what the other one needs. Both wait for ever |
| Least privilege | A login gets only the rights it really needs |

### What we built

| File | What it does |
|---|---|
| [PaymentService.java](../ledger/src/main/java/com/hawkx3/ledger/service/PaymentService.java) | The steps of a payment inside the bank |
| [IdempotencyGate.java](../ledger/src/main/java/com/hawkx3/ledger/service/IdempotencyGate.java) | One key, one payment |
| [PaymentRepository.java](../ledger/src/main/java/com/hawkx3/ledger/repository/PaymentRepository.java), [LedgerRepository.java](../ledger/src/main/java/com/hawkx3/ledger/repository/LedgerRepository.java) | The SQL |
| [PaymentController.java](../ledger/src/main/java/com/hawkx3/ledger/api/PaymentController.java), [AccountController.java](../ledger/src/main/java/com/hawkx3/ledger/api/AccountController.java) | The web addresses |
| [ApiErrorHandler.java](../ledger/src/main/java/com/hawkx3/ledger/api/ApiErrorHandler.java) | Turns errors into clear answers (400, 404, 409, 422) |
| [V3__payments_and_app_role.sql](../ledger/src/main/resources/db/migration/V3__payments_and_app_role.sql) | Tables for payments, history and keys. The app's own login |

### How it works, step by step

Open `payOnUs()` in `PaymentService.java`. The numbers are the same as in the code.

1. **Check the request.** Amount above zero, two different accounts, both exist. Errors here save nothing.
2. **Claim the key.** `INSERT ... ON CONFLICT DO NOTHING`. If 100 copies arrive together, Postgres lets exactly one insert win. The others get the saved payment back.
3. **Lock both accounts**, always the smaller id first.
4. **Decide.** Is the sender active? Is the receiver open? Is there enough money? The rows are locked, so the answer cannot change under our feet.
5. **Write** the payment, its first history line and the journal.
6. **Link the key** to the payment. Then `COMMIT`: all of it, or nothing.

**What a retry gets:**

| Situation | Answer |
|---|---|
| New key | A new payment |
| Same key, same content | The payment that already exists, with the header `Idempotent-Replayed: true` |
| Same key, first try still running | 409: try again in a moment |
| Same key, **different** content | 422: this is a bug in the app |

**The deadlock, with names.** A pays B, and B pays A at the same time. The first locks A and wants B. The second locks B and wants A. Both wait. If both must lock the smaller id first, one of them simply waits its turn.

**A refused payment is saved too** (`FAILED`, no journal). The customer can see it, and a retry gets the same answer.

**The app's login** `hawk_ledger` owns no table. It cannot delete, cannot change a balance and cannot switch off a guard, even if somebody takes over the app.

### What went wrong

`SELECT ... FOR UPDATE` needs the right to `UPDATE`. We did not want to give the app the right to change balances just to lock them. So the lock moved into a database function, `hawk_lock_accounts`, which runs with the owner's rights (`SECURITY DEFINER`) and does only this one thing.

### See it yourself

```powershell
cd ledger
.\mvnw.cmd test "-Dtest=PaymentServiceTest,LeastPrivilegeTest"
```

Measured: 100 copies made 1 payment. 400 payments in both directions had 0 deadlocks. Without the lock order, the same test fails with `deadlock detected`. 100,000 payments kept every book correct at about 263 per second.

### How to change it

- **A payment limit** (for example Rs 1,00,000): one more `else if` in step 4 with a new failure reason, in `payOnUs()` and in `OutwardPaymentService.pay()`. Add a test.
- **Careful:** never check the balance before the lock. Another payment could spend the money in between.
- **Small rewrite:** `requestHash()`.

### Interview questions

- **What if the same payment arrives 100 times?** The key has a unique constraint and is saved in the same transaction as the payment. One wins, 99 get the same answer.
- **Why not keep the keys in Redis?** Redis and Postgres cannot commit together. A crash between them could save the payment and lose the key.
- **How do you prevent deadlocks?** Everybody locks in the same order.
- **Why not use `SERIALIZABLE`?** It would also be correct, but failed transactions must be retried in a loop, and it is harder to see why something waited. Explicit locks on two rows are easier to explain.

---

## Phase 3: Payments to other banks

### The problem

Now a second system is involved: the UPI network. We ask it to pay, and no answer comes. Did the money move or not? If we guess wrong, the bank loses money.

### Words to know

| Word | Meaning |
|---|---|
| Switch | The computer in the middle that connects banks. Ours is a simulator |
| Outward / inward | Money leaving to, or arriving from, another bank |
| RRN | The reference number of a payment in the network. One number is paid at most once |
| Timeout | We stopped waiting. It does **not** mean "failed" |
| VOID | "Never accept this number, even if it arrives later" |
| Recovery worker | A background job that finishes payments that were left open |
| Backoff | Wait longer after each try: 1 s, 2 s, 4 s ... |
| `SKIP LOCKED` | "Give me rows that nobody else is working on" |
| Compare-and-set | Change the row only if it is still as I expect (`WHERE state = 'PENDING'`) |

### What we built

| File | What it does |
|---|---|
| [app.py](../src/hawk/switch/app.py), [store.py](../src/hawk/switch/store.py) | The pretend network. It can lose requests, lose answers, be late or refuse. It writes the truth into **its own** database |
| [OutwardPaymentService.java](../ledger/src/main/java/com/hawkx3/ledger/service/OutwardPaymentService.java) | Sending money out |
| [InwardService.java](../ledger/src/main/java/com/hawkx3/ledger/service/InwardService.java) | Money coming in, once per RRN |
| [RecoveryDecision.java](../ledger/src/main/java/com/hawkx3/ledger/core/RecoveryDecision.java) | The decision, as one small pure function |
| [RecoveryWorker.java](../ledger/src/main/java/com/hawkx3/ledger/service/RecoveryWorker.java), [PaymentResolver.java](../ledger/src/main/java/com/hawkx3/ledger/service/PaymentResolver.java) | Ask the network, then finish the payment |
| [CrashPoints.java](../ledger/src/main/java/com/hawkx3/ledger/service/CrashPoints.java) | Places where a test can make the program "die" |
| [kill_test.py](../src/hawk/phase3/kill_test.py) | Really kills the ledger while payments are running |

### How it works, step by step

**Sending money** (`OutwardPaymentService.pay`):

1. **First transaction (TX1):** take the money from the sender, park it in account 2200, save the payment as `PENDING` with a new RRN. Commit.
2. **Ask the switch.** No transaction is open now.
3. **Second transaction (TX2):** yes = `POSTED`. No = `REVERSED`, with a new journal that gives the money back.
4. No answer = it stays `PENDING`, and the caller gets HTTP 202 ("accepted, not finished").

**Two rules you must be able to explain:**

- **Save first, then call.** If we crash after the call, the `PENDING` payment is still there and tells us to go and ask.
- **Never hold a lock while waiting for another system.** A slow network would freeze customers' accounts.

**Finding out the truth** (`RecoveryDecision.decide`):

| The switch says | We do | Why |
|---|---|---|
| SUCCESS | Post | The money is gone |
| FAILED or VOIDED | Give it back | A final no |
| NOT_FOUND, young payment | Wait | The request may still be on its way |
| NOT_FOUND, old payment | VOID first, then decide | See below |
| No answer | Wait | We know nothing |

**Why VOID is needed.** Imagine: "not found", so we give the money back. One minute later the old request arrives and the network pays. The customer has the money and the shop has it too. The bank paid twice. VOID closes that door before we give anything back.

**Two workers at once** never do the same payment twice: `SKIP LOCKED` gives them different rows, and `WHERE state = 'PENDING'` lets only one finish.

### What went wrong

- **The kill that killed nothing.** On this laptop, `java` is a small launcher that starts the real Java as a child. The test killed the launcher, and the real ledger went on happily. We found it a week later, in Phase 6. The old result was marked invalid in [PHASE3_RESULTS.md](PHASE3_RESULTS.md), the test now kills the whole process tree and checks that the ledger is really gone, and the repeated test passed. **Lesson: check that your attack really happened.**
- We planted a bug on purpose: "not found" = give the money back at once. Three tests failed, and one showed exactly the double payment described above.

### See it yourself

```powershell
cd ledger
.\mvnw.cmd test "-Dtest=CrashMapTest,OutwardPaymentTest,RecoveryDecisionTest"
```

`CrashMapTest` crashes at 11 different points. Each time, our books and the network's truth must agree afterwards.

### How to change it

- **Waiting times:** `backoff-base`, `backoff-max` and `void-after` in [application.yaml](../ledger/src/main/resources/application.yaml). Careful with a very small `void-after`: slow but good payments would be cancelled.
- **A new kind of network fault:** the modes in `switch/app.py`, plus a test.
- **Small rewrite:** `RecoveryDecision.decide()`.

### Interview questions

- **The network does not answer. What do you do?** Keep it `PENDING` and ask later. A timeout means "unknown", not "failed".
- **Why debit before the call?** Otherwise a crash after the call leaves money that moved with no trace in our books.
- **Why does the switch have its own database?** So that the ledger cannot cheat by looking at the answer. The ledger's login cannot even connect to it.
- **What if recovery and the first request finish at the same time?** The update has `WHERE state = 'PENDING'`. One changes 1 row, the other changes 0 rows and stops.

---

## Phase 4: Telling everybody what happened

### The problem

Other programs must know about each payment. The obvious idea is: save in Postgres, then send to Kafka. But a crash between the two loses the message. The other way round is worse: a message about money that never moved. This is the **dual-write problem**.

### Words to know

| Word | Meaning |
|---|---|
| Event | A small note: "this happened". Never changed afterwards |
| Outbox | A normal table in the same database, where events are saved together with the money |
| Outbox Event Router | The part of Debezium that turns outbox rows into Kafka messages |
| Message key | Messages with the same key go to the same partition, so they stay in order |
| Event contract / schema | The agreed shape of an event |
| UUIDv7 | An id that sorts by time |

### What we built

| File | What it does |
|---|---|
| [V5__outbox_events.sql](../ledger/src/main/resources/db/migration/V5__outbox_events.sql) | The outbox table, and triggers that fill it |
| [hawk-outbox-connector.json](../connect/hawk-outbox-connector.json) | Debezium's settings (explained in [connect/README.md](../connect/README.md)) |
| [schemas/events/](../schemas/events/) | The two contracts |
| [verifier.py](../src/hawk/phase4/verifier.py) | A reader that checks: no copies, no holes, right order |
| [kill_test.py](../src/hawk/phase4/kill_test.py) | Kills Debezium, Kafka and the verifier while payments run |

### How it works, step by step

1. A ledger line is saved. A trigger writes one event into `outbox`, in the **same transaction**. Both are saved or none.
2. Debezium reads the outbox from the WAL, with its own login that can read nothing else.
3. It sends each event to one of two topics: `hawk.ledger.entries.v1` or `hawk.ledger.payments.v1`.
4. The key is the account, so the events of one account stay in order.
5. The reader ignores an `event_id` it has already seen.
6. It checks `account_seq`: after 3 must come 4. If 5 comes, it stops trusting this account until 4 has arrived.

**Why a trigger and not Java code?** Somebody can forget a line of Java in a new feature. A trigger cannot be forgotten.

**Copies are fine, holes are not.** A copy can be recognised by its id. A missing event leaves a wrong balance and no sign of it, except the hole in the numbers.

### What went wrong

- Debezium leaves out fields that are `null`. Forty good events looked broken. We made those fields optional in the contract.
- After Kafka Connect crashed, some events of one account were in the wrong order (32 before 28). The new task had started again from an older position. The reader now holds early events until the missing one arrives. **Lesson: "ordered" is true only while nothing crashes.**

### See it yourself

```powershell
uv run pytest tests/phase4 -q
uv run python -m hawk.phase4.kill_test
```

The second one needs the built ledger, see [STATUS.md](STATUS.md#how-to-run). Measured: 10,080 events in Postgres, 10,080 different events in Kafka, 0 lost, 4,838 copies ignored. Payments went on while Kafka was dead.

### How to change it

- **A new field in an event:** new migration with the changed trigger function (see V8 as an example), add the field as **optional** in `schemas/events/`. Phase 8 explains why.
- **Small rewrite:** `check_seq()` in `verifier.py`.

### Interview questions

- **Why outbox plus Debezium?** Two systems cannot commit together. One transaction in Postgres can.
- **At-least-once or exactly-once?** Delivery is at-least-once. The effect is exactly-once, because readers remove copies by id.
- **Why is the account the key?** Order matters per account, and Kafka keeps order only inside one partition.

---

## Phase 5: Comparing with the outside world

### The problem

So far the bank trusted itself. A real bank gets a file from the network that says what was really paid. The file can have mistakes, and so can we. We have to find every difference and name it.

### Words to know

| Word | Meaning |
|---|---|
| Clearing | Agreeing who owes how much |
| Settlement | Really moving that money at the central bank |
| Netting | We owe 10,000 and get 7,000, so only 3,000 moves |
| Reconciliation | Comparing several records of the same money |
| Break | A difference |
| Suspense account | Where unexplained money waits (1900) |
| HMAC signature | A code made from the file and a secret key. Change one byte and it no longer fits |
| Control total | The number of lines and the sum, written in the file so that a cut file is noticed |
| Precision | Of the differences we reported, how many were real? |
| Recall | Of the real differences, how many did we find? |

### What we built

| File | What it does |
|---|---|
| [settlement.py](../src/hawk/switch/settlement.py) | The network closes the day and writes a signed file. It can put 8 kinds of faults in, and keeps a hidden answer key |
| [fileformat.py](../src/hawk/recon/fileformat.py) | Checks the file before anybody believes it |
| [classify.py](../src/hawk/recon/classify.py) | One RRN in, one verdict out |
| [engine.py](../src/hawk/recon/engine.py) | Loads the three sources, saves breaks, asks the ledger to post the settlement |
| [SettlementService.java](../ledger/src/main/java/com/hawkx3/ledger/service/SettlementService.java), [AdjustmentService.java](../ledger/src/main/java/com/hawkx3/ledger/service/AdjustmentService.java) | Post the journals |
| [recon_test.py](../src/hawk/phase5/recon_test.py) | Measures how good the detection is |

### How it works, step by step

1. **Check the file**, in this order: size, name, characters, **signature**, header, each line, totals. The signature comes before we read the content, because nothing in a forged file can be trusted.
2. **Remember it by its fingerprint** (SHA-256). The same file twice: ignored. A different file for the same day: refused.
3. **Collect three opinions** for each RRN: our ledger, the network's log, the file.
4. **Classify.** The first rule that fits wins:

| Verdict | Meaning |
|---|---|
| MATCHED | All agree |
| TIMING | Not there yet, but still in time |
| MISSING_IN_SETTLEMENT | We and the network have it, the file does not |
| MISSING_IN_NETWORK | We posted it, the network says no |
| MISSING_IN_LEDGER | The network paid, we know nothing |
| UNKNOWN_SETTLEMENT | Only the file knows it |
| AMOUNT_MISMATCH | Different amounts |
| STATUS_MISMATCH | We say "no money moved", others say it did |
| DUPLICATE | The same RRN twice in one source |

5. **Post the settlement.** Only matched money leaves the clearing accounts. The rest goes to suspense, because it moved but nobody can explain it yet.
6. **A person decides** about each open break. A correction must go through suspense, must have a reason, and is a new journal.

**Why three sources and not two?** With two you see that they disagree. With three you see who is probably wrong.

**Why both precision and recall?** A checker that reports everything finds all faults and is useless. A checker that reports nothing is never wrong and also useless.

### What went wrong

A test wanted to prove that corrections cannot be deleted, and it passed. But the table was empty: deleting nothing always works. The test now creates its own row first. **Lesson: an empty test proves nothing.**

### See it yourself

```powershell
uv run pytest tests/recon -q
```

Measured on the real stack: 32 planted faults of 8 kinds, all found, no false alarm. **Honest limit:** each fault was clean, one per payment. Real files are messier.

### How to change it

- **How late a line may come:** `GRACE_CYCLES` in `classify.py`.
- **A new kind of break:** a rule in `classify.py`, a line in the table of `test_classify.py`, a fault in `settlement.py`, and the database check in a new migration.
- **Small rewrite:** `classify()`.

### Interview questions

- **What is H11?** Every paisa in the clearing accounts must be explained: unsettled payments plus open breaks equal the balance.
- **Why does reconciliation have its own read-only login?** The checker must not be able to change what it checks.
- **Why HMAC and not only a checksum?** A checksum shows damage. Anybody can make a new one for a forged file. For HMAC you need the secret key.

---

## Phase 6: The judge and the attacks

### The problem

Each part has tests. But is the **whole** bank right, after everything that happened to it? We need a judge who does not trust anybody, and an attacker who tries hard.

### Words to know

| Word | Meaning |
|---|---|
| Invariant | Something that must always be true |
| Snapshot (`REPEATABLE READ`) | The transaction sees the database as it was at one moment, even if others go on writing |
| Pure function | Same input, same output, touches nothing else. Easy to test |
| Chaos test | Breaking things on purpose and checking the result |
| Exit code | The number a program returns. 0 = good, anything else = not good |

### What we built

| File | What it does |
|---|---|
| [sources.py](../src/hawk/prove/sources.py) | Reads Postgres, the switch, Kafka and the lake |
| [snapshot.py](../src/hawk/prove/snapshot.py) | The picture of the bank, as plain objects |
| [checks.py](../src/hawk/prove/checks.py) | The checks, P01 to P22 |
| [scenarios.py](../src/hawk/chaos/scenarios.py) | The attacks |
| [stack.py](../src/hawk/chaos/stack.py) | Wipes and starts everything |
| [cli.py](../src/hawk/cli.py) | Makes the command `hawk` |

### The 12 rules

| Rule | In simple words | Who enforces it | Judge's check |
|---|---|---|---|
| H1 | In every journal, debits equal credits | Trigger at COMMIT | P01 |
| H2 | Posted lines are never changed | Triggers and rights | The other checks notice it |
| H3 | Whole paise above zero | `BIGINT`, `CHECK` | P02 |
| H4 | One key, at most one payment | Primary key | P06 |
| H5 | One RRN, at most once | Unique index | P07 |
| H6 | No customer below zero | `CHECK` and lock | P04 |
| H7 | Balance = sum of its lines | Trigger | P03 |
| H8 | Only allowed state changes | Trigger and Java | P08, P09 |
| H9 | Every change has its event, and no event is invented | Outbox trigger | P12, P13, P19, P21 |
| H10 | No hole in an account's numbers | Row lock | P11 |
| H11 | Clearing money is explained | | P17, P18 |
| H12 | The lake's totals = the ledger's totals | | P22 |

The other checks look at the whole: P05 the books balance, P10 journals without a payment are valid, P14 nothing is still moving, P15 the network agrees, P16 settlement follows from the files, P20 broken messages are in quarantine.

### How it works, step by step

**`hawk prove`:**

1. Wait until nothing is moving.
2. Read Postgres in **one** read-only snapshot, so all tables show the same moment.
3. Then read the switch, and then Kafka. Kafka comes later on purpose: every event of our picture must be there by then.
4. Run every check. Each one is a pure function on the picture.
5. Exit code 0 = proved, 1 = something is wrong, 2 = a source could not be read. A check that could not run says **SKIP**, never PASS.

**Why does the judge work out "matched" again and not use `classify()`?** If it used the same code, a bug in that code would fool both. The judge shares nothing with what it judges.

**`hawk chaos` (Break the Bank), today 12 scenarios:**

| Scenario | What we do to the bank |
|---|---|
| `judge_can_fail` | Damage the books on purpose. The **judge** must notice |
| `same_payment_100_times` | 100 copies at the same instant |
| `opposite_transfers` | A pays B and B pays A, on 16 threads |
| `switch_timeout_after_money` | The network pays, but its answer is lost |
| `kill_ledger_mid_payment` | Bad network, and the ledger is killed |
| `kill_debezium_and_kafka` | Both killed while people pay |
| `consumer_dupes_and_reorder` | Copies, wrong order, one lost event |
| `settlement_faults` | 32 planted faults in the files |
| `settlement_file_attacks` | Forged, cut, repeated and late files |
| `kill_spark_mid_batch` | Spark killed at 5 points (Phases 7 and 8) |
| `poison_event` | Broken messages (Phase 7) |
| `add_schema_field` | The event format changes while running (Phase 8) |

After **every** scenario the judge looks at the whole bank.

**Two layers of safety.** First the guards in the database refuse the damage. To test the judge, we switch the guards off as superuser, damage the data, and the judge must find it.

### What went wrong

The first five full runs failed, always because of the test machinery and never because of the bank. The most important ones:

- The kill that killed nothing (see Phase 3).
- The attacking thread crashed quietly, so Kafka was never killed and the test passed. Now the scenario fails unless both were really killed.
- Kafka Connect needed 167 seconds to start because it searched every plugin file. One setting (`service_load`) made it 16 seconds.

### See it yourself

```powershell
uv run pytest tests/prove -q
uv run hawk prove
uv run hawk chaos --list
```

**CAREFUL:** `hawk chaos` without `--list` first **wipes** Hawk's local data. A full run takes 1 to 2 hours.

### How to change it

- **A new check:** write a function `p23_...` in `checks.py`, add it to `CHECKS`, and add a corruption to `CORRUPTIONS` in [test_checks.py](../tests/prove/test_checks.py). A test fails if a check has no corruption, so you cannot forget it.
- **A new attack:** a function in `scenarios.py`, added to `SCENARIOS`. It must check that the attack really happened.
- **Small rewrite:** `p01_journals_balanced`.

### Interview questions

- **How do you know the judge works?** We damage the books in 46 ways, and each time the right check must fail.
- **Does `hawk prove` show that there are no bugs?** No. It shows that the books are right after the attacks we thought of. If wrong data is wrong in the same way everywhere, it would pass.
- **Why one snapshot?** Otherwise a payment between two reads would look like a mistake.

---

## Phase 7: The data lake, bronze

### The problem

Kafka is a pipe, not an archive: old messages are deleted. We want to keep every message for ever, in a form that can be searched, and one broken message must not stop everything behind it.

### Words to know

| Word | Meaning |
|---|---|
| Data lake / lakehouse | Cheap files, used like database tables |
| Parquet | A file format that stores data column by column. Small and fast to add up |
| Spark | A program that works on large data in parallel |
| Structured Streaming | Spark reads new data in small batches (**micro-batches**) |
| Checkpoint | Spark's notebook: "batch 7 started", "batch 7 finished" |
| Bronze | The first layer: everything exactly as it arrived |
| Poison message | A message that cannot be read or breaks the contract |
| DLQ (dead-letter queue) | The quarantine for poison. Ours is a table with the reason |

### What we built

| File | What it does |
|---|---|
| [bronze_job.py](../src/hawk/lake/bronze_job.py) | Kafka to bronze, and poison to the quarantine |
| [runner.py](../src/hawk/lake/runner.py) | Starts Spark in a container, and can kill it for tests |
| [contract.py](../src/hawk/prove/contract.py) | The judge's own check of an event, in plain Python |
| [lakeread.py](../src/hawk/prove/lakeread.py) | The judge reads the lake's files **without** Spark |
| [contract_cases.json](../tests/lake/contract_cases.json) | Example events, good and broken, for both checkers |

### How it works, step by step

1. Spark starts, reads everything new since its checkpoint, and stops again (`Trigger.AvailableNow`). A laptop cannot keep Spark running all day.
2. Each message is checked: `NOT_JSON`, `NOT_OBJECT`, `WRONG_TYPE`, `MISSING:field`, `BAD:field`, or good.
3. **Every** message goes into `bronze.events`, byte for byte. Broken ones also go into `bronze.dlq` with the reason.
4. Each write carries a label: "batch 7 of this query".

**What if Spark dies in the middle?** After a restart it does batch 7 again. Before writing, it looks if the label "batch 7" is already on the table. If yes, it skips the write. So nothing is saved twice.

There are two tables, and Iceberg cannot save both in one step. That is why each table has its own label.

**Two checkers, written separately.** One in Spark, one in Python. Both must give the same verdict on all examples. If the judge used Spark's code, it would repeat Spark's mistakes.

### What went wrong

- The first damage test "passed": Git Bash had changed a path, Spark never started, nothing was damaged. We saw it because the line `TAMPER_DONE` was missing.
- One full run failed because the laptop went to sleep and the time limit went on counting.
- The first run was slow: each batch was read twice, only to count it. Counting once and keeping the batch in memory fixed that.

### See it yourself

```powershell
uv run hawk lake selftest
uv run hawk lake bronze
uv run hawk lake show
```

Each Spark run needs about a minute just to start.

### How to change it

- **Batch size:** `HAWK_BRONZE_MAX_OFFSETS`. Smaller = less memory, more batches.
- **Careful:** never delete the checkpoint folder alone. Spark would read everything again while the tables still have it. `hawk chaos` wipes both together.

### Interview questions

- **How does a repeated batch not save twice?** The batch id is saved in the table's own metadata, in the same commit as the data.
- **Why keep broken messages?** To find out later what went wrong, and so that "every Kafka message is in bronze" can be checked.
- **Why Iceberg and not just Parquet files?** Iceberg adds safe commits, versions, and columns that can change. With bare files, a reader can see half of a write.

---

## Phase 8: Silver, gold, and changing the format

### The problem

Bronze is raw text. Nobody can ask it "how much moved yesterday?". And the event format will change one day: old and new events must live together.

### Words to know

| Word | Meaning |
|---|---|
| Silver | Clean rows with real types, one per event |
| Gold | Ready answers: totals per day |
| MERGE | Compare new rows with the table: insert the unknown ones, skip the known ones |
| Late event | Yesterday's event that arrives today |
| Schema evolution | Changing the shape of the data without breaking old readers |
| Time travel | Reading a table as it was at an older snapshot |
| Business day | The bank's day, here in India time, not UTC |

### What we built

| File | What it does |
|---|---|
| [silver_gold.py](../src/hawk/lake/silver_gold.py) | Bronze to silver to gold, then 13 quality checks |
| [V8__event_currency.sql](../ledger/src/main/resources/db/migration/V8__event_currency.sql) | A real format change: events now say `"currency": "INR"` |
| [test_schema_compat.py](../tests/lake/test_schema_compat.py) | Refuses changes that would break old readers |
| P21, P22 in [checks.py](../src/hawk/prove/checks.py) | Silver = ledger, gold = ledger |

### How it works, step by step

1. Take the new, valid bronze rows.
2. Remove copies inside the batch.
3. `MERGE` into silver by `event_id`.
4. For each payment that was touched, work out its newest state from its whole history. The highest version wins, whatever the order of arrival.
5. For each **day** that was touched, build the gold totals of that day again from silver, and replace the day in one step.
6. Run the quality checks.

**Each layer protects itself from repeats in its own way:**

| Layer | Trick |
|---|---|
| Bronze | A label per batch |
| Silver | `MERGE` by event id |
| Gold | Build the whole day again and replace it |

**Why gold never adds.** "Add 500 to yesterday" done twice is wrong. "Yesterday is 12,500" done twice is right.

**Changing the format safely:** only add, and only optional fields. Never remove, rename or make something required. Then old events are still good, and old readers ignore what they do not know. A bigger change needs a new topic, `v2`.

### What went wrong

- A test compared a value with itself, so it could never fail. We rewrote it.
- The quality checks took 191 seconds because each one read the tables again. Reading each table once brought it to 12 to 29 seconds.
- Spark ran out of memory because other projects shared the same Docker. The run now tries once more after exactly this error. That is safe because repeats are harmless.
- After Kafka was killed, Kafka Connect waited exactly 300 seconds before it worked again. That is its default when a worker disappears. We set it to 10 seconds. The setting is loaded, but the wait has not come up again, so the 10 seconds were never measured.

### See it yourself

```powershell
uv run hawk lake run
uv run hawk prove --catch-up-lake
```

Final result: 12 of 12 scenarios, 22 of 22 checks after each. When Spark was killed between two gold tables, they really disagreed by Rs 962.61. After the restart, both equalled the ledger.

### How to change it

- **A new gold table:** a function like the others in `rebuild_gold()`, a quality check, and a comparison in `p22`.
- **Another time zone:** `HAWK_BUSINESS_TZ` in `silver_gold.py` **and** `IST` in `checks.py`.
- **Small rewrite:** `merge_new()`.

### Interview questions

- **Bronze, silver, gold: why three layers?** Bronze is the truth as it arrived, silver is clean, gold is quick to read. If we find a bug in silver, we build it again from bronze.
- **What do you do with late events?** They carry their own time. We find their day and build that day again.
- **Difference between the quality checks and `hawk prove`?** The quality checks belong to the pipeline and compare the lake with itself. The judge compares the lake with the ledger.

---

## Phase 9: Simulated mules and simple rules

### The problem

A **money mule** is a person whose account is used to pass on stolen money. We want to find such accounts. We have no real fraud data, and it would be wrong to use any. So we need a simulator, and it must not make the task too easy.

### Words to know

| Word | Meaning |
|---|---|
| Feature | A number that describes behaviour, for example "different senders today" |
| Baseline | The simple solution that a clever one must beat |
| Data leakage | The model secretly sees the future or the answer |
| Train / validation / test | Learn on the first days, choose settings on the next, take the exam on the last |
| False alarm | An honest customer who is reported |

### What we built

| File | What it does |
|---|---|
| [simulate.py](../src/hawk/risk/simulate.py) | 60 days, 228,292 payments, 180 attacks of 6 kinds |
| [features.py](../src/hawk/risk/features.py) | Turns an account's history into numbers |
| [rules.py](../src/hawk/risk/rules.py) | Seven plain rules |
| [dataset.py](../src/hawk/risk/dataset.py), `lock.json` | The fixed exam: data, days, hidden attack kinds |
| [evaluate.py](../src/hawk/risk/evaluate.py) | The marks |

**The six attacks:** many victims pay one account (`fan_in`), money goes straight through (`pass_through`), many small amounts under a limit (`smurfing`), several hops (`layering`), money in a circle (`circular`), a sleeping account wakes up (`dormant`). The last two appear **only** in the exam days, to see if a detector finds something new.

### How it works, step by step

1. Invent honest people. Some do things that look like mules: sharing a bill, selling from home, saving circles. Without them the task would be a joke.
2. Add the attacks.
3. For every payment, compute the features of the account **at that moment**. `features()` stops at the time `now`, so it cannot see the future.
4. A victim complains days later, and 10% never do. Training only knows complaints that had arrived by then.
5. The rules add up points. For example: 7 or more different senders today = 0.30.

### What went wrong

- The simulator gave different data on each run, although the seed was the same. The reason: Python's `set` has no fixed order. Sorting fixed it.
- The first version was too easy: honest people almost never received a large sum. We noticed because the model was suspiciously good. We changed the simulator **once** and wrote it down in [decision 0011](decisions/0011-mule-simulation-and-fair-evaluation.md).

### See it yourself

```powershell
uv sync --group risk
uv run --group risk pytest tests/risk -q
```

The rules caught 21% of the mule days with 1% false alarms.

### How to change it

- **Rule limits:** the `CHANGE ME` numbers in `rules.py`. Then run `hawk risk compare` again.
- **A new feature:** one line in `features()`, and a sentence for it in `WORDS` in `model.py`. A test fails if the sentence is missing.
- **Careful:** changing `simulate.py` changes the exam. A test stops you, because old and new results could no longer be compared.

### Interview questions

- **Why split by time and not at random?** With a random split the model learns from Friday to judge Wednesday. In real life it only knows the past.
- **Why keep simple rules at all?** They are fast, everybody understands them, and they show if a model is worth its cost.

---

## Phase 10: The LightGBM model

### The problem

Rules look at one sign at a time. A mule often shows several weak signs together.

### Words to know

| Word | Meaning |
|---|---|
| Decision tree | A list of yes/no questions that ends in a score |
| LightGBM | Many small trees, each one correcting the mistakes of those before it (**gradient boosting**) |
| Early stopping | Stop adding trees when the validation days no longer get better |
| Threshold / alarm level | From which score on we raise an alarm |
| PR-AUC | One number for the whole trade between precision and recall. Good when fraud is rare |
| SHAP values | How much each feature pushed this score up or down |

### What we built

[model.py](../src/hawk/risk/model.py) trains and explains. [compare.py](../src/hawk/risk/compare.py) runs the exam for every detector and saves the winner.

### How it works, step by step

1. Learn from days 0 to 34.
2. Use days 35 to 44 to decide when to stop and to set the alarm level, so that at most 1% of honest account-days are reported.
3. Never touch the level again. Take the exam on days 45 to 59.
4. For each alarm, take the three features that pushed the score most and say them in words.

**How we know there is no leakage:** a test changes **every** number and answer in the exam days and trains again. The new model must be exactly the same.

**Why not accuracy?** If 1 in 100 is a mule, a program that always says "honest" is 99% accurate and finds nobody.

### See it yourself

```powershell
uv run hawk risk compare
```

This takes about 8 minutes. The result on the exam days:

| | Rules | LightGBM | LightGBM + graph | GNN |
|---|---:|---:|---:|---:|
| Mule days caught (recall) | 21% | 89% | 92% | 83% |
| False alarms | 1.0% | 0.5% | 0.5% | 0.5% |
| Caught, attack kinds never seen before | 8% | 87% | 90% | 83% |

**Do not say "Hawk catches 89% of mules".** We wrote the attacks. Say: "On simulated data, with a fair test, the model beat the rules."

### How to change it

`PARAMS` in `model.py`. Choose with the validation days, never with the exam days.

### Interview questions

- **How do you explain a decision to a customer?** With the three strongest reasons in plain words, for example "most of today's money left within 30 minutes".
- **What if fraudsters change their behaviour?** The model gets worse. You watch the results, collect new cases and train again. We tested two unseen kinds, but they were also ours.

---

## Phase 11: Graphs and the neural network

### The problem

Mules work in groups. Looking at one account at a time misses the network of accounts.

### Words to know

| Word | Meaning |
|---|---|
| Graph | Points (accounts) and arrows (payments) |
| Fan-in / fan-out | How many pay this account / how many it pays |
| Cycle | A path that comes back to its start |
| Component | Accounts that are connected somehow |
| GNN (graph neural network) | A model in which each account also learns from its neighbours |
| GraphSAGE | A simple GNN: mix my numbers with the average of my neighbours, twice |

### What we built

[graph.py](../src/hawk/risk/graph.py) builds a picture of the network every hour. [gnn.py](../src/hawk/risk/gnn.py) is a small GraphSAGE in PyTorch.

### How it works, step by step

1. Every hour, take the payments of the last 3 days and compute numbers per account: fan-in, fan-out, is it in a circle, how large is its group.
2. **A picture made at 10:00 may be used only from 10:05**, because in real life computing it takes time. Forgetting this is a very common leak.
3. Give these numbers to LightGBM as extra columns.
4. Train the GNN and compare.

**The rule was written before the first run:** the GNN stays only if it beats LightGBM twice, overall and on unseen attacks. It lost both. So it was dropped.

**The live model is the plain LightGBM.** The graph version was 2 to 3 points better in the exam, but choosing by the exam result would be cheating. On the validation days it was not better enough.

### Interview questions

- **You built a neural network and threw it away?** Yes. It was more complex and worse. Reporting that is part of the work.
- **How do you prevent leakage in graph features?** Every snapshot has a time from which it may be used, one function decides it, and a test checks every row.

---

## Phase 12: The live bank and the Control Room

### The problem

Until now everything was a test. Now it all runs together, live, with a page where people can watch and break things. And if the risk part dies, payments must go on.

### Words to know

| Word | Meaning |
|---|---|
| Control API | The Python program behind the page |
| Server-Sent Events (SSE) | The server keeps sending news over one open connection |
| CSRF | Another website uses your browser to press buttons on ours |
| DNS rebinding | A trick to make a website's name point at your own computer |
| Fail open | If the check is broken, business goes on. The opposite is **fail closed** |
| Training-serving skew | Live code computes a feature differently from training code |

### What we built

| File | What it does |
|---|---|
| [worker.py](../src/hawk/risk/worker.py) | Reads payments from Kafka, scores them, asks for a block |
| [InternalRiskController.java](../ledger/src/main/java/com/hawkx3/ledger/api/InternalRiskController.java) | The only thing the worker may ask for: block or unblock |
| [V9__risk_alerts.sql](../ledger/src/main/resources/db/migration/V9__risk_alerts.sql) | Alerts, and a login that can write nothing else |
| [bank.py](../src/hawk/live/bank.py) | Starts the bank, makes traffic, runs attacks |
| [app.py](../src/hawk/live/app.py) | The web addresses for the page |
| [frame.py](../src/hawk/live/frame.py) | One photo of the bank per second |
| [web/src/](../web/src/) | The page |

### How it works, step by step

1. `hawk live` starts the containers, the ledger and the risk worker, opens 40 customers and 5 shops, and lets them pay.
2. A payment is posted. Its event reaches Kafka. The worker computes the features with **the same function as in training**.
3. If the score is above the alarm level, the worker saves an alert with the reasons and asks the ledger to block outgoing payments of this account.
4. The next payment of this account is refused with `SENDER_NOT_ACTIVE`. Money can still come in.
5. Once a second a photo of the bank goes to the page.
6. A person can say "this customer is fine", and the account is opened again.

**Why check after the payment and not before?** Before = every payment waits for the model, and a broken model stops the bank. After = the first stolen payment gets through. We chose "after" and say so openly.

**What if the worker dies?** Payments go on. When it is back, it reads Kafka from the beginning and catches up. Each account can have only one alert per day (primary key), so repeats do nothing.

**The page has no login, so:** it listens only on this laptop (`127.0.0.1`), every button press needs a special header that other websites cannot send, and requests for a foreign host name are refused.

### What went wrong

- The worker started before the Kafka topic existed, got nothing and looked healthy. Now it waits for the topic.
- Connections to `localhost` took 8 seconds. Windows tries the IPv6 address first, and Docker listens only on IPv4. We use `127.0.0.1` everywhere.
- A question for the monitoring ("how far behind are you?") took too long and killed the worker. Now the answer may be "unknown".

All three were found only by running everything for real.

### See it yourself

```powershell
cd web; npm ci; npm run build; cd ..
uv run hawk live
```

Then open http://127.0.0.1:8070. `hawk live --drill` runs a fixed script, but **wipes the data first**. Measured in the drill: 3 of 3 mules blocked, second attack refused at every hop, 22 of 22 checks.

**Honest limit:** in a longer run, 2 of 40 honest customers were blocked too.

### How to change it

- **More customers, faster payments:** `PEOPLE`, `SHOPS`, `RATE` in `bank.py`.
- **A new number on the page:** one SQL line in `frame.py`, the type in `feed.ts`, then draw it.
- **A new button:** a method in `bank.py`, a step class in `app.py`, a card in `Break.tsx`, and the same thing in `sim.ts` for the public version.

### Interview questions

- **How do you avoid training-serving skew?** Training and live call the same `features()`. A test compares the numbers.
- **What can the risk worker do in the worst case?** Block outgoing payments. It can never move money.

---

## Phase 13: One run on AWS

### The problem

Does it work only on my laptop? We wanted to run it once in the cloud, without paying and without forgetting a machine.

### Words to know

| Word | Meaning |
|---|---|
| Terraform | You describe the cloud in files; it builds and removes exactly that |
| EC2 / S3 / IAM | A rented computer / file storage / who may do what |
| Role | Rights without a password. The machine gets one |
| Security group | A firewall. Ours has no way in |
| Budget alert | An email when costs reach a limit. It does **not** stop anything |

### What we built

[main.tf](../infra/aws/main.tf) describes everything. [run.sh](../infra/aws/run.sh) runs on the machine. [run.ps1](../infra/aws/run.ps1) starts or removes it. [infra/aws/README.md](../infra/aws/README.md) has the steps.

### How it works, step by step

1. Pack the code and upload it to a private bucket.
2. A machine starts. Its **first** command is a timer that turns it off after 4 hours. "Turned off" is set to mean "deleted".
3. It installs everything, trains the model, runs all attacks and the live drill.
4. It uploads the results and turns itself off.
5. `run.ps1 -Destroy` removes the rest.

### What went wrong

Run 1 failed after 7 minutes, and the error message was lost, because the machine had no right to list its own bucket. We fixed the rights, uploaded the log first and separately, and practised in the same Linux on the laptop. There we saw the real reason: a missing Docker plugin (`buildx`). Run 2 passed: 12 of 12, and the drill, in about 30 minutes, for about $0.05 of credit (an estimate, not a bill). Everything was deleted the same day.

**Lesson:** make sure you can read the error before you need it.

### Interview questions

- **How do you avoid a surprise bill?** The machine deletes itself. The budget mail is only a second line, because it can be hours late.
- **Where are the AWS keys?** There are none. The person signs in through the browser, the machine has a role.
- **Was it running as a service?** No. One machine, one run. I say so in the README.

---

## Phase 14: Public demo and load test

### The problem

Nobody installs Docker to look at a project. And we wanted to know how fast it really is.

### What we built

- **The public page** https://hawk-x3.alanchrist.workers.dev. The real bank cannot run there. So [sim.ts](../web/src/sim.ts) is a small bank inside the visitor's browser, with the same rules in small. A recording of one real run can be played too ([make_recording.py](../web/make_recording.py)). The page always says which one you see.
- **A load test** with k6: [onus.js](../loadtest/onus.js).
- **[INTERVIEW.md](INTERVIEW.md)** and the README.

### Words to know

| Word | Meaning |
|---|---|
| p99 | 99 of 100 requests were faster than this. The slowest ones are what people complain about |
| Throughput | Payments per second |
| Static site | Only files, no server program. Cheap and hard to attack |

### The honest result

The goal was p99 under 100 ms. It was reached at 10 per second and in two of three runs at 25 per second. It was missed at 50 and above. All 15,309 payments were correct. So: correct always, fast enough only sometimes, on one busy laptop. See [LOADTEST.md](LOADTEST.md).

### See it yourself

```powershell
cd web
npm test
npm run build:demo
```

### Interview questions

- **Why p99 and not the average?** An average hides the slow ones. With 50 payments a second, 1 in 100 is somebody every two seconds.
- **What would you do to make it faster?** Measure first. Then: a machine of its own for Postgres, connection pool size, fewer round trips per payment, and splitting accounts over several databases.
- **Is the public page the real bank?** No, it is a small model in the browser, and it says so.

---

## After the phases: security and the airport page

**Security check.** The biggest finding: the ledger and the switch could be reached from the same Wi-Fi, without a login. Now everything listens on `127.0.0.1` only. A file name from the network could have written outside our folder (**path traversal**). Now only names of the right form are accepted. Libraries and container images were compared with lists of known holes. What is still open is written in [STATUS.md](STATUS.md#open).

**The page became an airport.** A payment is a plane, the payment's record is a boarding pass, `PENDING` is a plane that circles. The reason: people who do not know banking understand an airport. [DESIGN.md](../DESIGN.md) has the rules for colours, letters and motion.

| Page file | What it draws |
|---|---|
| [App.tsx](../web/src/App.tsx) | The frame around everything, and the runway at the top |
| [Story.tsx](../web/src/Story.tsx) | The scroll story on the first page |
| [Home.tsx](../web/src/Home.tsx) | Stamps, money words, what it is made of |
| [Break.tsx](../web/src/Break.tsx) | Build a simulation or start a disaster |
| [Watch.tsx](../web/src/Watch.tsx), [Airfield.tsx](../web/src/Airfield.tsx) | The board, the pass, the moving planes |
| [Follow.tsx](../web/src/Follow.tsx) | One payment, step by step |
| [Security.tsx](../web/src/Security.tsx), [Prove.tsx](../web/src/Prove.tsx) | Who was stopped, and the final check |
| [feed.ts](../web/src/feed.ts) | Where the data comes from: real bank, browser model or recording |
| [sim.ts](../web/src/sim.ts) | The small bank in the browser |
| [style.css](../web/src/style.css) | All colours and sizes. The settings are at the top, in `:root` |

---

## Change recipes

Always the same way: change one thing, run the test of that part, then `hawk prove`.

| I want to ... | Where | Test |
|---|---|---|
| Change a colour or a size on the page | `:root` in `web/src/style.css` | `npm test`, `npm run build` |
| Change a text on the page | The page file above. Search for the old text | `npm run build` |
| Change names or amounts in the scroll story | `Story.tsx` | Look at it in the browser |
| Add a payment limit | `PaymentService.payOnUs` and `OutwardPaymentService.pay` | `PaymentServiceTest` |
| Add a column or a table | New file `V10__what_it_does.sql`. **Never** edit V1 to V9 | All Java tests |
| Add a web address to the ledger | A controller in `api/`, logic in `service/`, SQL in `repository/` | `LedgerApiTest` |
| Wait longer for the network | `application.yaml` | `OutwardPaymentTest` |
| Add a check to the judge | `checks.py` and `test_checks.py` | `pytest tests/prove` |
| Add an attack | `scenarios.py` | `hawk chaos --only name` (**wipes data**) |
| Make the risk rules stricter | `rules.py` | `pytest tests/risk`, `hawk risk compare` |
| Update a version | `versions.env`, `pyproject.toml`, `ledger/pom.xml` or `web/package.json` | Everything |

**If something fails:**

| You see | Look here |
|---|---|
| `Could not find a valid Docker environment` | Docker Desktop is not running |
| `Validate failed: Migrations have failed validation` / checksum mismatch | Somebody edited an old `V*.sql`. Put it back with git |
| `Port 8080 was already in use` | An old ledger is still running |
| `hawk prove` says SKIP | A source was not read. It says which one |
| `hawk prove` says FAIL | Read the examples it prints. Start with the lowest P number: later ones are often only a result of it |
| The page says "Down" for the risk worker | It died or was killed. Payments still work |

**Start and stop:**

```powershell
docker compose --env-file versions.env --profile core up -d
docker compose --env-file versions.env --profile core stop
```

`stop` keeps the data. `down -v` **deletes** it.

---

## Interview practice

### The 60-second version

> Hawk X3 is a simulated UPI bank. I wanted to find out how a bank can crash in the middle of a payment and still know where every paisa is. The core is a double-entry ledger in Java, and the important rules live in Postgres, so even a bug in my code cannot save unbalanced books. Events go through an outbox and Debezium to Kafka, and Spark builds a data lake from them. A separate program, which can only read, compares the ledger, the network, the settlement file, Kafka and the lake with 22 checks. Then I attack it: 12 scenarios, such as killing the ledger or sending one payment 100 times. After each one, all checks must pass. There is also a model that finds simulated money mules. All data is invented, and it ran on one laptop and once on AWS.

### Questions about you and the project

- **Did you write this yourself?** Tell the truth: I built it with an AI assistant that wrote the code. I decided what to build, studied it, and can explain and change it. Then offer to show a change.
- **What was the hardest bug?** The kill test that killed nothing (Phase 3 and 6). It shows how a green test can lie.
- **What would you do differently?** For example: run the tests on GitHub from the first day, not at the end.
- **What is missing for a real bank?** Logins on the APIs, several copies of everything, a real settlement calendar, two people for each correction, keys in special hardware, real fraud data. See [ARCHITECTURE.md section 17](ARCHITECTURE.md#17-what-changes-at-real-bank-scale).
- **Why so many tools for a small project?** To learn how they fail together. For a small real product I would start with Java and Postgres only.

### Explain it with a pen

Practise drawing these without looking:

1. The payment to another bank: TX1, call, TX2. Mark the places where it can crash, and say what happens.
2. Why commit-then-send to Kafka loses events, and how the outbox fixes it.
3. The settlement example: 10,000 out, 7,000 in, 3,000 moves.
4. Spark dies in the middle of batch 7. What does each layer do?

More short answers: [INTERVIEW.md](INTERVIEW.md).

### Check yourself

You know the project when you can answer these without help:

- [ ] Why can nobody save an unbalanced journal, not even with SQL?
- [ ] Why is the smaller account id locked first?
- [ ] Why is a timeout not a failure, and what does VOID do?
- [ ] What would be lost without the outbox?
- [ ] What is the difference between a copy and a hole in the events?
- [ ] Why does settlement send some money to suspense?
- [ ] Why does the judge not use the code it judges?
- [ ] Why does gold replace a day and never add to it?
- [ ] How did we make sure that the model does not see the future?
- [ ] What still works when the risk worker is dead?
- [ ] Which three results in this project are weak, and why?

---

## Word list

| Word | Short meaning | Phase |
|---|---|---|
| Append-only | Only adding is allowed | 1 |
| At-least-once | Never lost, maybe twice | 0, 4 |
| Break | A difference between records | 5 |
| CDC | Reading changes from the database log | 0 |
| Checkpoint | Spark's saved position | 7 |
| Compare-and-set | Change only if it is still as expected | 3 |
| Consumer | A program that reads from Kafka | 0 |
| Deadlock | Two wait for each other for ever | 2 |
| DLQ | Quarantine for broken messages | 7 |
| Double-entry | Every movement written twice | 1 |
| Feature | A number that describes behaviour | 9 |
| Idempotent | Doing it again changes nothing | 2 |
| Invariant | Something that must always be true | 6 |
| Journal | The lines of one money event | 1 |
| Leakage | The model sees what it should not know | 9 |
| Migration | A numbered change of the database | 1 |
| Offset | The number of a Kafka message | 0 |
| Outbox | Events saved together with the money | 4 |
| Partition | A part of a topic that keeps its order | 0 |
| Precision / recall | Were the alarms right / did we find all | 5, 9 |
| RRN | The network's number of a payment | 3 |
| Settlement | Banks really pay each other | 5 |
| Snapshot | The state at one moment | 6, 7 |
| Suspense | Where unexplained money waits | 5 |
| Transaction | All or nothing | 2 |
| VOID | Never accept this number again | 3 |
| WAL | The log Postgres writes first | 0 |
