# Support

For help with AI Document Processor, start with the repository documentation:

- [README.md](README.md) for the quick start and architecture overview
- [docs/OFFICIAL-DEPLOYMENT-GUIDE.md](docs/OFFICIAL-DEPLOYMENT-GUIDE.md) for deployment options and troubleshooting
- [docs/troubleShootingGuide.md](docs/troubleShootingGuide.md) for additional diagnostics
- [docs/operations.md](docs/operations.md) for health checks, stuck documents and key rotation

If you need help from the maintainers, open a GitHub issue and include:

- the deployment option you are using (`Dedicated` or `FlexConsumption`)
- whether network isolation is enabled, and the `BLOB_TRIGGER_SOURCE` value
- whether human review is on, and in which mode (key or Entra)
- the deployed commit and versions from `GET /api/health` (see
  [operations](docs/operations.md#check-health-and-the-deployed-commit)), or the
  `BUILD_COMMIT` app setting
- the Azure region and any quota-related errors
- the failing command or hook (`azd provision`, `azd deploy`, `preprovision`, `postprovision`, `predeploy`, `postdeploy`, or local startup)
- relevant logs with secrets, keys, connection strings, and tenant-specific data removed

Support is limited to the documentation and GitHub Issues for this project.

For security vulnerabilities, do not open a public issue. Follow [SECURITY.md](SECURITY.md).
