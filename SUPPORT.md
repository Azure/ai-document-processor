# Support

For help with AI Document Processor, start with the repository documentation:

- [README.md](README.md) for the quick start and architecture overview
- [docs/OFFICIAL-DEPLOYMENT-GUIDE.md](docs/OFFICIAL-DEPLOYMENT-GUIDE.md) for deployment options and troubleshooting
- [docs/troubleShootingGuide.md](docs/troubleShootingGuide.md) for additional diagnostics

If you need help from the maintainers, open a GitHub issue and include:

- the deployment option you are using (`Dedicated` or `FlexConsumption`)
- whether network isolation is enabled
- the Azure region and any quota-related errors
- the failing command or hook (`azd provision`, `azd deploy`, `postprovision`, `postdeploy`, or local startup)
- relevant logs with secrets, keys, connection strings, and tenant-specific data removed

Support is limited to the documentation and GitHub Issues for this project.

For security vulnerabilities, do not open a public issue. Follow [SECURITY.md](SECURITY.md).
