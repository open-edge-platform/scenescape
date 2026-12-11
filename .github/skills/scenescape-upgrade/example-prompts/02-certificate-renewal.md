<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — Certificate renewal without credential rotation

## Prompt

```text
Our SceneScape web certificate expires next week. Renew it without changing the database password, MQTT auth, or Django secret.
```

## Expected agent behavior

1. Runs or proposes certificate-check before certificate-renew.
2. States that renewal preserves database, MQTT, Django, admin, and service authentication credentials.
3. Does not invoke clean-secrets or init-secrets.
4. Explains that the default lost CA passphrase requires complete TLS trust-set replacement rather than leaf-only renewal.
5. Asks for certificate domain and extra SAN settings if needed, but never asks for secret values.
6. Requires confirmation before certificate-renew and identifies external clients that need the new CA.
