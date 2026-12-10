# Changelog

## Unreleased pipeline fixes

The multidict pin is 6.7.1, replacing the yanked 6.3.0 release and including its
subsequent memory-leak corrections without a major-version change.

Telemetry queries distinguish redacted payload metadata from content, use HTTP
status for rate errors, and inspect actual Durable scheduling/failure fields.

Chat history lazily reuses one Cosmos client per worker, including concurrent first
use. All three model chat-history writes are best effort, with content-free case
warnings. Failed diagnostic writes no longer discard a model result or cause its
retry.

App Configuration connection strings are no longer logged by the configuration
fallback. The original leak required that fallback path; standard deployments
that successfully use the endpoint and managed identity did not log the string.
Regression checks use a fake value with the endpoint setting absent.

Document and prompt content logging is now opt-in through `LOG_CONTENT`, which
defaults to `false`. Durable input and output tracing is disabled by default.
