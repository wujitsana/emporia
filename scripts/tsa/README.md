# Pinned timestamping certificates

`scripts/verify_field.py` checks a field day's public timestamp (docs/protocol.md §3.29, item 4) with the `openssl`
command against the certificates kept here, never against a certificate the relay or the token supplies:

- `freetsa-cacert.crt`: the root certificate of the default service (`https://freetsa.org/tsr`).
- `freetsa-tsa.crt`: the service's signing certificate.

A day whose stamp cannot be checked (openssl or these files missing) is reported as "NOT CHECKED", never as proven.
A relay that names another service (`EMPORIA_FIELD_TIMESTAMP`) is checked with `--tsa-ca FILE` (and `--tsa-cert FILE`).
When the service renews its certificates, add the new files beside the old ones under new names and point the
verifier's defaults at them; stamps made under the old ones are still checked with `--tsa-ca`.

Fetched 2026-12-22 from `https://freetsa.org/files/` (`cacert.pem`, `tsa.crt`). SHA-256 of each certificate:

- root: `A6:37:9E:7C:EC:C0:5F:AA:3C:BF:07:60:13:D7:45:E3:27:BB:BA:A3:8C:0B:9A:F2:24:69:D4:70:1D:18:AA:BC`, valid to 2041-03-07
- signing: `32:E8:41:A9:5C:C1:16:41:01:FF:DE:41:29:8E:F2:FC:75:C1:C4:37:2E:F0:95:E8:8A:6B:BD:47:DF:B1:91:FC`, valid to 2040-02-02
