# variables.tf - everything you may want to change. The first two go into terraform.tfvars (ignored by git).
variable "account_id" {
  type        = string
  description = "The only AWS account this may touch."
}

variable "alert_email" {
  type        = string
  description = "Where the budget mails go. AWS sees this address."
}

variable "region" {
  type    = string
  default = "ap-south-1" # Mumbai.
}

variable "instance_type" {
  type    = string
  default = "m7i-flex.large" # 2 CPUs, 8 GB: the same memory as Docker has on the laptop. Allowed on the Free plan.
}

variable "max_minutes" {
  type    = number
  default = 240 # CHANGE ME: the machine deletes itself after this long, finished or not.
}
