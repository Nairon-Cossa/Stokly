# Changelog

## 1.1.0

- Added secure password recovery by one-time e-mail token and password change.
- Added 30-minute idle timeout, 12-hour absolute session lifetime, secure cookie settings and session revocation.
- Expanded audit trail for login/logout, stock, product, employee, sale, return and subscription operations.
- Added PostgreSQL production schema/adapter and SQLite-to-PostgreSQL migration utility.
- Added scheduled daily backups, retention, optional S3-compatible off-site upload and restore utility.
- Added movement filters/pagination, partial returns, full sale cancellation and idempotent sale requests.
- Added kg/g and L/ml conversion in purchases, stock adjustments and recipes.
- Added subscription grace period, e-mail notices and automatic suspension/reactivation.
- Added row-level Excel validation preview and installable PWA assets/mobile refinements.
- Existing SQLite 1.0.0 data is migrated automatically at startup; old sessions require login again.
