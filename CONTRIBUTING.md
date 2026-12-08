# Contributing to Prism

Thank you for your interest in contributing to Prism.

## Submitting Changes

1. Fork the repository and create a feature or fix branch from `main`.
2. Keep changes small and focused on one issue or feature.
3. Run the full verification suite locally before opening a pull request:
   ```bash
   PYTHONDONTWRITEBYTECODE=1 make test
   ```
   This runs `scripts/package_marketing_assets.py --check`, `scripts/test_red.py`, `terraform fmt -check`, and `terraform validate`.
4. Never commit customer state, credentials, or runtime files (`terraform.tfvars`, `terraform.tfvars.json`, `terraform.tfstate`, `config/license_allocations.json`, `backend.hcl`, or anything under `deployments/`).
5. Open a pull request against `main` with a clear summary of what changed and how it was verified.

## License

By contributing to this repository, you agree that your contributions will be licensed under the [Apache License 2.0](LICENSE).
