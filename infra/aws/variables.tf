# variables.tf - everything you may want to change. The first two go into terraform.tfvars (ignored by git).
variable "account_id" {
  # No default: you must type it yourself.
  type        = string
  description = "The only AWS account this may touch."
}

# Where the budget warnings go. Never saved in the repository.
variable "alert_email" {
  type        = string
  description = "Where the budget mails go. AWS sees this address."
}

# CHANGE ME: the AWS region.
variable "region" {
  type    = string
  default = "ap-south-1" # Mumbai.
}

# CHANGE ME: the size of the machine. CAREFUL: a bigger one costs more.
variable "instance_type" {
  type    = string
  default = "m7i-flex.large" # 2 CPUs, 8 GB: the same memory as Docker has on the laptop. Allowed on the Free plan.
}

# After this many minutes the machine turns itself off.
variable "max_minutes" {
  type    = number
  default = 240 # CHANGE ME: the machine deletes itself after this long, finished or not.
}
