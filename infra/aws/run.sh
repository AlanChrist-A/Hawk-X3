#!/bin/bash
# run.sh - what the AWS machine does by itself: install, run Break the Bank and the live drill, save results, delete itself.
# Terraform fills in $${...} names written with ONE dollar and braces: bucket, region, minutes.
shutdown -h +${minutes} # CAREFUL: the FIRST line on purpose. Whatever breaks below, the machine ends and the bill stops.
# Write everything into one log file.
exec > /var/log/hawk.log 2>&1
# -u = an unknown variable is an error, -x = show each command, pipefail = notice errors inside a pipe.
set -uxo pipefail
# This script runs as root without a login, so set the usual paths by hand.
export HOME=/root PATH=/root/.local/bin:$PATH PYTHONUNBUFFERED=1
save() { # Runs at the very end, also after a failure.
  aws s3 cp /var/log/hawk.log "s3://${bucket}/results/hawk.log" --region ${region} # The log first, on its own: it explains a failure.
  aws s3 sync data "s3://${bucket}/results" --region ${region} --exclude "warehouse/*" --exclude "lake/*" --exclude "mlruns/*"
  # Turn off. The machine is set to delete itself when it stops.
  shutdown -h now
}
# trap = run "save" at the end in any case, even after an error.
trap save EXIT
# The log goes to S3 every 2 minutes, so the run can be watched without opening a shell on the machine.
(while sleep 120; do aws s3 cp /var/log/hawk.log "s3://${bucket}/results/hawk.log" --region ${region} --only-show-errors; done) &
# Install Docker, Java and unzip.
dnf install -y docker java-25-amazon-corretto-devel unzip
# Start Docker now and after each restart.
systemctl enable --now docker
# Docker Compose is an extra plugin.
mkdir -p /usr/libexec/docker/cli-plugins
curl -fsSL https://github.com/docker/compose/releases/download/v2.40.3/docker-compose-linux-x86_64 -o /usr/libexec/docker/cli-plugins/docker-compose
curl -fsSL https://github.com/docker/buildx/releases/download/v0.39.1/buildx-v0.39.1.linux-amd64 -o /usr/libexec/docker/cli-plugins/docker-buildx # Compose needs it to build the switch image.
chmod +x /usr/libexec/docker/cli-plugins/docker-*
# uv installs Python and our packages.
curl -LsSf https://astral.sh/uv/install.sh | sh
mkdir -p /opt/hawk-x3 && cd /opt/hawk-x3 # The folder name matters: Docker Compose names the project after it.
# Get our code from the bucket.
aws s3 cp "s3://${bucket}/code/hawk.zip" /tmp/hawk.zip --region ${region} && unzip -q /tmp/hawk.zip
# Make the build script runnable and create the folder for the results.
chmod +x ledger/mvnw && mkdir -p data
# On Linux a container reaches the host through Docker's bridge address, not through 127.0.0.1. The security group lets nobody in.
export HAWK_LEDGER_BIND=0.0.0.0
uv sync --group risk # With pytest: chaos runs the judge's own tests first.
# Compare the risk models.
uv run hawk risk compare
# The big test. $? = did it pass (0) or not.
uv run hawk chaos; echo "hawk chaos exit $?" >> data/verdict.txt
# The live test with its fixed script.
uv run hawk live --drill; echo "hawk live --drill exit $?" >> data/verdict.txt
# Write the daily totals as a Parquet file, for the SQL query in Athena.
uv run python infra/aws/export_gold.py
