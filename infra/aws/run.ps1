# run.ps1 - packs the project and creates the AWS run. `.\run.ps1 -Destroy` removes everything again.
# CAREFUL: Terraform shows the plan and waits for you to type "yes"; read it.
param([switch]$Destroy)
# Stop at the first error.
$ErrorActionPreference = "Stop"
# Work in this folder, wherever the script was started.
Set-Location $PSScriptRoot
$root = Resolve-Path "$PSScriptRoot\..\.."
# Pack the code. Not needed for deleting, unless the zip is missing.
if (-not $Destroy -or -not (Test-Path hawk.zip)) {
    # Only what the machine needs: no data, no build output, no virtual environment, no .local folder.
    Remove-Item hawk.zip -ErrorAction SilentlyContinue
    & "$env:SystemRoot\System32\tar.exe" -a -c -f hawk.zip -C $root --exclude=target --exclude=__pycache__ --exclude=node_modules src ledger schemas db connect tests infra/aws/export_gold.py compose.yaml versions.env pyproject.toml uv.lock README.md
    if ($LASTEXITCODE -ne 0) { throw "packing failed" }
}
# Download the AWS plugin.
terraform init
if ($LASTEXITCODE -ne 0) { throw "terraform init failed" }
# Shows a plan first and asks. Only "yes" changes anything.
if ($Destroy) { terraform destroy } else { terraform apply }
