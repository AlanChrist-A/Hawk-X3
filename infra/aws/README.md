# Phase 13: a short AWS run

One machine starts, runs the whole project once (`hawk risk compare`, `hawk chaos`, `hawk live --drill`), saves the results to S3 and deletes itself.

**Status (Dec 23, 2026): passed on the second run.** All 12 chaos scenarios with 22 of 22 checks after each, and the live drill. See [What happened](#what-happened).

## What it costs

- Made for AWS's **Free plan**: it uses credit, not your card.
- Machine: `m7i-flex.large`, about $0.10 of credit an hour. It ends itself after 4 hours (`max_minutes`), so about $0.40 at most.
- A $5 monthly budget mails you at $1, $3 and $5, and when the month is heading past $5. CAREFUL: it only sends mail, and it can be hours late. The 4-hour timer is what really stops the machine.

## Before the first run

1. Sign in: `aws login --profile hawk --region ap-south-1`. It opens your browser. Do not create long-lived access keys.
2. Check that the account is on the Free plan: `aws freetier get-account-plan-state --profile hawk --region us-east-1`.
3. Create `terraform.tfvars` in this folder (git ignores it):

```hcl
account_id  = "123456789012"      # Your account. Terraform refuses to touch any other one.
alert_email = "you@example.com"   # Gets the budget mails.
```

## Run it

```powershell
.\run.ps1
```

Terraform prints the plan and waits. Read it, then type `yes`. The machine sends its log to S3 every 2 minutes:

```powershell
aws s3 cp s3://<bucket>/results/hawk.log - --profile hawk
```

When the machine is gone, download everything. `verdict.txt` must show exit 0 twice.

```powershell
aws s3 sync s3://<bucket>/results ..\..\data\aws --profile hawk
```

## Remove everything

```powershell
.\run.ps1 -Destroy
```

Check **Billing > Bills** the next day and write the real cost into `docs/STATUS.md`.

## Safety

| Risk | Guard |
|---|---|
| A forgotten machine | The first line of `run.sh` starts a shutdown timer, and shutdown means terminate |
| Someone reaches the machine | No inbound port. Shell access only through SSM and your AWS login |
| Leaked results | The bucket is private and encrypted, and files are deleted after 7 days |
| Leaked keys | None exist. The machine uses a role that can only read the code and write the results |

`terraform.tfstate` stays on your laptop and is ignored by git.

## What happened

**Run 1, Dec 23, 2026: failed after about 7 minutes.** Installing everything and `hawk risk compare` worked. `hawk chaos` and `hawk live --drill` both stopped while starting Docker, and no error message survived: the machine was not allowed to list its own bucket, so the last upload failed. Changed since then: the list permission, the log is uploaded first and on its own, and Docker's build plugin is installed. A rehearsal in the same Linux on the laptop confirmed that this was missing: `compose build requires buildx 0.17 or later`.

**Rehearsal, Dec 23, 2026: passed.** The fixed script's steps ran in an Amazon Linux 2023 container on the laptop, without the AWS parts: `hawk risk compare` (same model result as on Windows), 5 of the 12 chaos scenarios, the full live drill (22 of 22) and the gold export. Not rehearsed: the other 7 scenarios, the uploads to S3 and the self-delete.

**Run 2, Dec 23, 2026: passed.** One `m7i-flex.large` (2 vCPU, 8 GB), about 30 minutes from start to self-delete.

| | AWS | Laptop, same night |
|---|---:|---:|
| `hawk chaos`, 12 of 12 passed, prove 22/22 after each | 22.8 min | 54.9 min |
| `hawk live --drill`: from worker restart to the ring blocked | 2.6 s | 20.7 s and 25.8 s (Dec 22) |
| Mules blocked / honest customers alerted | 3 of 3 / 0 | 3 of 3 / 0 |

- `verdict.txt`: `hawk chaos exit 0`, `hawk live --drill exit 0`. The results are in `data/aws/run2` (not in git).
- The S3 uploads and the self-delete worked. No machine or disk was left running.
- **Cost:** about $0.05 of credit, worked out from the time, not read from a bill. AWS still showed the full $120 right after the run; its numbers lag by hours.
- **Removed on Dec 23, 17:29:** `.\run.ps1 -Destroy` deleted all 11 items. Checked with AWS afterwards: no Hawk bucket, role, security group, machine, disk or budget is left.
- At that time AWS still showed $0 spent and $120 of credit.
