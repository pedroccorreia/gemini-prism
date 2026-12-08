# Security Policy

## Reporting a Vulnerability

Please do **not** report security vulnerabilities, leaked credentials, or customer-specific infrastructure details in public GitHub issues.

Instead, report security issues privately using GitHub Security Advisories (**Security > Advisories > New draft security advisory**) on this repository.

## Secret Hygiene

Prism is designed to keep credentials out of Git history and Terraform plan output:
- Pass connector credentials via `TF_VAR_*` environment variables or `0600` `.env.*` files inside gitignored `deployments/<customer>/` directories.
- Never attach `terraform.tfstate`, `.tfplan` files, `.env.*` files, or real OAuth tokens to bug reports or pull requests.
