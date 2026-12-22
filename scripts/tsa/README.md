# Pinned timestamping certificates

`scripts/verify_field.py` checks a field day's public timestamp (docs/protocol.md §3.29, item 4) with the `openssl`
command against the certificates kept here, never against a certificate the relay or the token supplies:

- `freetsa-cacert.pem`: the root certificate of the default service (`https://freetsa.org/tsr`).
- `freetsa-tsa.crt`: the service's signing certificate.

A day whose stamp cannot be checked (openssl or these files missing) is reported as "NOT CHECKED", never as proven.
A relay that names another service (`EMPORIA_FIELD_TIMESTAMP`) is checked with `--tsa-ca FILE` (and `--tsa-cert FILE`).
When the service renews its certificates, add the new files beside the old ones under new names and point the
verifier's defaults at them; stamps made under the old ones are still checked with `--tsa-ca`.
