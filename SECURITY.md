# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `v0.6.1` (`main`) | :white_check_mark: |
| Older releases | :x: |

## Security Baseline

- **Zero hardcoded secrets or machine paths**: No credentials, API tokens, or local filesystem paths are stored in source control.
- **MCP & Agent Safety**: Keep tool execution least-privilege, validate `Host`/`Origin` headers on local HTTP endpoints, and enforce explicit approval gates before mutating local state.

- **Fail-closed defaults**: Unverified external inputs, unsafe redirects, and elevated actions are rejected unless explicitly configured.

## Reporting a Vulnerability

Please **do not** open a public issue with exploit details or sensitive traces.

1. Submit a private report via GitHub Security Advisories:
   `https://github.com/yangdw2024/omni-desktop-mcp/security/advisories/new`
2. Include reproduction steps, affected version/commit, and potential impact.
3. Maintainers aim to acknowledge reports within **72 hours** and publish a verified fix promptly.
