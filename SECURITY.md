# Security Policy

## Reporting a Vulnerability

If you discover a security issue in `uptime-api`, please report it privately to the repository maintainer via GitHub Security Advisories rather than opening a public issue.

## Best Practices

- Always pass credentials (`UPTIME_KUMA_PASSWORD`, `UPTIME_KUMA_TOKEN`, notification tokens) through environment variables or secret managers (such as Ansible Vault).
- Never commit `.env` files or unmasked `export --reveal-secrets` output to version control.
