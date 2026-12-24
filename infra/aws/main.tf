# =============================================================================
# main.tf - Phase 13: one short, throw-away AWS run of Hawk X3 (ARCHITECTURE.md section 19).
#
# What this creates: a budget alarm, one private S3 bucket for the results, and one EC2 machine that runs the
#   whole project once, then DELETES ITSELF. Same pattern as Paisa-X.
# What it does not create: NAT gateway, load balancer, MSK, RDS, EMR, Athena, own encryption keys (USD 1 a month each).
# CAREFUL: the machine uses up about USD 0.10 of Free plan credit an hour. Read README.md in this folder first.
# Safe to change: variables.tf.
# =============================================================================
terraform {
  # The versions of Terraform and of the AWS plugin.
  required_version = ">= 1.10"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
}

# Which AWS we talk to: one region and one account only.
provider "aws" {
  region              = var.region
  profile             = "hawk"                    # Short-lived keys from `aws login --profile hawk`.
  allowed_account_ids = [var.account_id]          # CAREFUL: refuses to touch any other account.
  default_tags { tags = { project = "hawk-x3" } } # Every cost line can be found by this tag.
}

# Use the network that every AWS account already has.
data "aws_vpc" "default" { default = true }
data "aws_ssm_parameter" "image" { # Always Amazon's newest Linux image.
  # AWS itself tells us the newest Amazon Linux image.
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

# ---- 1. The alarm comes first: everything that costs money depends on it.
resource "aws_budgets_budget" "cap" {
  # The budget: mails at 1, 3 and 5 dollars.
  name         = "hawk-x3"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = "5"
  limit_unit   = "USD"
  # Count what was really used. Credits must not hide it.
  cost_types {
    include_credit = false # CAREFUL: count spend BEFORE credits, or the mails stay silent until the credits are gone.
    include_refund = false
  }
  dynamic "notification" { # Mails at USD 1, 3 and 5, and when the month is forecast to pass 5.
    # Each pair is: kind of warning, percent of the 5 dollars.
    for_each = [["ACTUAL", 20], ["ACTUAL", 60], ["ACTUAL", 100], ["FORECASTED", 100]]
    content { # CAREFUL: a budget only sends mail, and hours late. The real stop is the self-destruct in run.sh.
      notification_type          = notification.value[0]
      threshold                  = notification.value[1]
      threshold_type             = "PERCENTAGE"
      comparison_operator        = "GREATER_THAN"
      subscriber_email_addresses = [var.alert_email]
    }
  }
}

# ---- 2. Storage: encrypted, never public, emptied after a week.
resource "aws_s3_bucket" "hawk" {
  # AWS adds random letters, because bucket names are unique in the whole world.
  bucket_prefix = "hawk-x3-"
  depends_on    = [aws_budgets_budget.cap]
  force_destroy = true # `terraform destroy` may delete it with its files. They are copies.
}

# Nobody outside may ever read this bucket.
resource "aws_s3_bucket_public_access_block" "hawk" {
  bucket                  = aws_s3_bucket.hawk.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Files are stored encrypted.
resource "aws_s3_bucket_server_side_encryption_configuration" "hawk" {
  bucket = aws_s3_bucket.hawk.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # Amazon's own key: free.
    }
  }
}

# Delete everything after 7 days, in case we forget it.
resource "aws_s3_bucket_lifecycle_configuration" "hawk" {
  bucket = aws_s3_bucket.hawk.id
  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration { days = 7 }
  }
}

resource "aws_s3_object" "code" { # The project, zipped by run.ps1. No secrets inside: it holds only local practice passwords.
  # Upload the code. filemd5 = a fingerprint, so a changed file is uploaded again.
  bucket      = aws_s3_bucket.hawk.id
  key         = "code/hawk.zip"
  source      = "${path.module}/hawk.zip"
  source_hash = filemd5("${path.module}/hawk.zip")
  depends_on  = [aws_s3_bucket_server_side_encryption_configuration.hawk]
}

# ---- 3. The machine's rights: read its code, write its results, be reached through SSM. Nothing else.
resource "aws_iam_role" "machine" {
  name_prefix = "hawk-x3-"
  # Only a machine (EC2) may use this role.
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ec2.amazonaws.com" } }]
  })
}

# What the machine may do: only read and write in our own bucket.
resource "aws_iam_role_policy" "machine" {
  role = aws_iam_role.machine.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "s3:GetObject", Resource = "${aws_s3_bucket.hawk.arn}/code/*" },
      { Effect = "Allow", Action = "s3:PutObject", Resource = "${aws_s3_bucket.hawk.arn}/results/*" },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = aws_s3_bucket.hawk.arn }, # `aws s3 sync` lists first. Without this, run 1 lost its results.
    ]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" { # Shell access without SSH keys or open ports.
  # Lets us open a session through AWS, without SSH and without an open port.
  role       = aws_iam_role.machine.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# The wrapper that ties the role to the machine.
resource "aws_iam_instance_profile" "machine" {
  name_prefix = "hawk-x3-"
  role        = aws_iam_role.machine.name
}

# The firewall. There is no "ingress" part, so nobody can get in.
resource "aws_security_group" "machine" {
  name_prefix = "hawk-x3-"
  description = "No way in; the internet out for packages"
  vpc_id      = data.aws_vpc.default.id
  # egress = going out. All allowed, for downloading packages.
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ---- 4. The machine.
resource "aws_instance" "hawk" {
  # The machine itself.
  ami                                  = data.aws_ssm_parameter.image.insecure_value
  instance_type                        = var.instance_type
  iam_instance_profile                 = aws_iam_instance_profile.machine.name
  vpc_security_group_ids               = [aws_security_group.machine.id]
  associate_public_ip_address          = true        # Needed to reach the internet without a NAT gateway (about USD 32 a month).
  instance_initiated_shutdown_behavior = "terminate" # CAREFUL: with the timer in run.sh, this is what stops the bill.
  # A changed start script means a new machine.
  user_data_replace_on_change          = true
  user_data = templatefile("${path.module}/run.sh", {
    bucket = aws_s3_bucket.hawk.id, region = var.region, minutes = var.max_minutes
  })
  metadata_options { http_tokens = "required" } # IMDSv2 only: a tricked web request cannot steal the role.
  # The disk: 30 GB, encrypted.
  root_block_device {
    volume_size = 30
    volume_type = "gp3"
    encrypted   = true
  }
  # Create the budget first, only then the things that cost money.
  tags       = { Name = "hawk-x3" }
  depends_on = [aws_budgets_budget.cap, aws_s3_object.code, aws_iam_role_policy.machine]
}

# Printed at the end, so that we can find both.
output "bucket" { value = aws_s3_bucket.hawk.id }
output "instance_id" { value = aws_instance.hawk.id }
