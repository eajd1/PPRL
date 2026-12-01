# Broker operation

The deployment retains HTTPS/mTLS, JSON token delivery, PostgreSQL matching and
the React dashboard. New submissions use the requested 11-token v7 scheme.
Groups A/B/C/D contribute their strongest matching token, capped at 8/5/5/5.
A total of at least 12 qualifies a pair; 6 to 11 is review. Group B is not required.
There are no fallback decisions for v7. Ambiguity, whole-group agreement and
same-hospital local-ID checks still apply.

See [broker/README.md](broker/README.md) for operation and
[docs/v7-token-upgrade.md](docs/v7-token-upgrade.md) for the upgrade.
