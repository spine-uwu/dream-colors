# Dream Colors API [On-Going]


A Django REST Framework backend for **Dream Colors**, an e-commerce platform for clothing and fabrics tailored for Bangladesh. It supports piece (`PCS`) and yardage (`GOJ`) inventory tracking, an immutable stock ledger, Cash on Delivery (`COD`) and **SSLCommerz v4** online payments (`BDT`), Bangladeshi mobile number normalization (`01XXXXXXXXX`), role-based administration, and store-local (`Asia/Dhaka`) analytics.

---

## Table of Contents

- [Features](#features)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [API Reference](#api-reference)
- [Core Business Rules](#core-business-rules)
- [Management Commands](#management-commands)
- [System Checks](#system-checks)
- [Testing & CI](#testing--ci)
- [License](#license)

---

## Features

- **Authentication & User Management (`users`)**
  - Custom `User` model with roles (`CUSTOMER`, `ADMIN`, `SELLER`), case-insensitive unique username/email, and unique Bangladeshi phone number (`01XXXXXXXXX`).
  - Expiring DRF token authentication (`ExpiringTokenAuthentication`, configurable TTL; default 14 days).
  - Self-service registration, login, logout, password change (revokes other sessions and issues a fresh token), and single-use email password reset links.
  - Customer address book scoped strictly to the authenticated owner.
  - Admin read / superuser write user management endpoints with an append-only `UserAuditLog` (never stores passwords).
  - Layered throttling per IP, username, email, and authenticated user.

- **Catalogue & Image Pipeline (`products`)**
  - Categories, brands, and products with case-insensitive unique names and collision-safe slug generation (with ASCII fallback for non-ASCII names such as Bangla).
  - Dual units of measure enforced at the database and service layers: `PCS` (whole numbers only) and `GOJ` (up to 3 decimal places).
  - Strict image validation via Pillow (JPEG, PNG, WebP only; max 25 MB, 40 MP, 12,000 px per side; no animated images or decompression bombs).
  - Automatic EXIF orientation handling and center-cropped `900×1200` WebP processing (`quality=85`), retry endpoint for failed processing, primary-image promotion on delete, and bulk upload (up to 20 images per request returning `207 Multi-Status`).
  - Public storefront hides inactive products, products in inactive categories, and unprocessed images.

- **Immutable Inventory Ledger (`products.services.inventory`)**
  - All stock changes go through `InventoryService.record_movement` using row-level locking (`select_for_update`), preventing negative stock and race conditions.
  - Full audit trail (`StockMovement`) across `RECEIPT`, `SALE`, `RETURN`, `DAMAGE`, `ADJUSTMENT`, and `RESTOCK` from `WEBSITE`, `FACEBOOK`, `MANUAL`, `SUPPLIER`, or `OTHER`.
  - Idempotent external tracking via unique `(source, source_reference)` constraints.

- **Cart (`cart`)**
  - One cart per user with decimal quantities (`quantity > 0`), unique product-per-cart DB constraint, and clear/add/update/remove operations.

- **Orders & Fulfillment (`orders`)**
  - Atomic checkout with consistent lock ordering across cart, items, and products; supports partial checkout via `cart_item_ids`.
  - Snapshots product name, unit price, quantity, unit, and shipping details onto the order so later catalogue/address edits never alter history.
  - Enforced order status machine with automatic stock deduction on `CONFIRMED` and automatic restock on cancellation from `CONFIRMED` or `PROCESSING`.
  - Separate `OrderStatusHistory` and `PaymentHistory` audit trails.
  - Owner-scoped customer endpoints (other customers' IDs return `404`; internal notes and staff authors are omitted).

- **Online Payments & Refunds (`payments`)**
  - **SSLCommerz v4** integration (`BDT 10.00` – `BDT 500,000.00`), disabled by default until credentials are supplied.
  - Never trusts browser redirects: every callback (`success`, `fail`, `cancel`, `ipn`) re-verifies with SSLCommerz's server-to-server Validation API and checks `tran_id`, amount, and currency.
  - Idempotent callbacks, external HTTP calls executed outside DB transactions, and a partial unique constraint guaranteeing at most one `SUCCEEDED` payment per order.
  - Duplicate captures are recorded as `DUPLICATE` for refunding; risky transactions set `review_required=True` and block order confirmation until cleared by an admin.
  - Full refund workflow (`Refund` model with one active refund per payment constraint), manual sync endpoints, and an append-only `PaymentEvent` log that strips sensitive credential fields.

- **Analytics (`analytics`)**
  - Read-only admin dashboard metrics bucketed in store-local time (`Asia/Dhaka` by default) rather than UTC.
  - Period-over-period overview, time-series sales (`day`/`week`/`month`), top products (by revenue or quantity per unit), category sales, and inventory health.

- **Security & Operations (`api`, `config`)**
  - Secure-by-default DRF config (`IsAuthenticated` globally, JSON-only renderer when `DEBUG=False`, strict `AllowAny` opt-in).
  - Production guards reject missing `SECRET_KEY`/`ALLOWED_HOSTS` and refuse previously leaked keys when `DEBUG=False`.
  - Security headers (`SECURE_SSL_REDIRECT`, secure/HttpOnly cookies, HSTS options, `nosniff`, `same-origin` referrer, `X_FRAME_OPTIONS = 'DENY'`) and custom JSON `404`/`500` handlers.
  - Liveness (`/health/`) and DB readiness (`/health/ready/`) endpoints exempt from HTTPS redirect, auth, and throttling.

---

## Tech Stack

| Layer | Technology |
| --- | --- |
| Language | Python 3.12+ |
| Framework | Django 6.1+, Django REST Framework 3.18+ |
| Database | PostgreSQL (tested with PostgreSQL 16 in CI) via `psycopg[binary]` |
| Filtering & CORS | `django-filter`, `django-cors-headers` |
| Imaging | Pillow 13+ (WebP output) |
| HTTP Client | `requests` (SSLCommerz v4 integration) |
| Cache / Throttling | `LocMemCache` (default) or Redis via `REDIS_URL` |
| Package Manager | [`uv`](https://docs.astral.sh/uv/) (`pyproject.toml`, `uv.lock`) |

---

## Project Structure

```text
dream-colors/
├── .github/workflows/ci.yml   # GitHub Actions CI (Postgres 16, check, migrate, test)
├── config/                    # Settings, root URLConf, ASGI/WSGI, JSON error handlers
├── api/                       # Health & readiness probes + hardening/permission tests
├── users/                     # Custom User, auth tokens, addresses, audit logs, password reset
├── products/                  # Categories, brands, products, image pipeline, stock ledger
├── cart/                      # Shopping cart and cart items
├── orders/                    # Checkout, state machine, histories, audit_inventory command
├── payments/                  # SSLCommerz v4 gateway, callbacks, refunds, reconciliation
├── analytics/                 # Store-local (Asia/Dhaka) read-only admin analytics
├── manage.py
├── pyproject.toml
└── uv.lock
```

---

## Quick Start

### Prerequisites

- Python **3.12+**
- [`uv`](https://docs.astral.sh/uv/)
- **PostgreSQL** (16 recommended)

### 1. Clone and install dependencies

```bash
git clone https://github.com/spine-uwu/dream-colors.git
cd dream-colors
uv sync --locked
```

### 2. Configure environment variables

Create a `.env` file in the project root (UTF-8 encoded). At minimum, PostgreSQL credentials and `DEBUG=True` are required for local development:

```env
DEBUG=True
DB_NAME=dream_colors
DB_USER=postgres
DB_PASSWORD=your_local_password
DB_HOST=localhost
DB_PORT=5432
```

> **Windows PowerShell tip:** Do not create `.env` with `>`, which writes UTF-16. Save it as UTF-8 in your editor or use `Set-Content -Encoding ascii`.

See [Configuration](#configuration) for all supported environment variables, including SSLCommerz, SMTP, Redis, and production security options.

### 3. Run checks, migrations, and create a superuser

```bash
uv run python manage.py check
uv run python manage.py migrate
uv run python manage.py createsuperuser
```

### 4. Start the development server

```bash
uv run python manage.py runserver
```

Verify the server is running:

- Liveness: `GET http://127.0.0.1:8000/health/`
- Readiness (checks PostgreSQL): `GET http://127.0.0.1:8000/health/ready/`
- Django Admin: `http://127.0.0.1:8000/admin/`

---

## Configuration

All environment-specific settings are read from environment variables (or `.env`, unless `ENV_FILE=""` is set). Real environment variables always override `.env`.

### Core

| Variable | Default | Notes |
| --- | --- | --- |
| `ENV_FILE` | `<BASE_DIR>/.env` | Set to `""` to disable loading a `.env` file. |
| `DEBUG` | `False` | Enables browsable DRF API and local defaults. |
| `SECRET_KEY` | *(required when `DEBUG=False`)* | Generate with `get_random_secret_key()`. Compromised historical keys are rejected when `DEBUG=False`. |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` *(dev only)* | Comma-separated hostnames; required when `DEBUG=False` (except during tests). |
| `MEDIA_ROOT` | `<BASE_DIR>/media` | Filesystem root for original and processed product images. |
| `LOG_LEVEL` | `INFO` (`CRITICAL` in tests) | Root console logger level. |

### Database (PostgreSQL)

| Variable | Default | Notes |
| --- | --- | --- |
| `DB_NAME` | `django-db` | Database name. |
| `DB_USER` | `postgres` | Database user. |
| `DB_PASSWORD` | *(required)* | App refuses to start without it. |
| `DB_HOST` | `localhost` | Database host. |
| `DB_PORT` | `5432` | Database port. |
| `DB_CONN_MAX_AGE` | `60` (`0` in tests) | Persistent connection lifetime (seconds) with health checks enabled. |
| `DB_SSLMODE` | *(unset)* | Optional PostgreSQL `sslmode` option (e.g., `require`). |

### Auth & Password Reset

| Variable | Default | Notes |
| --- | --- | --- |
| `AUTH_TOKEN_TTL_DAYS` | `14` | API token lifetime in days. |
| `PASSWORD_RESET_TIMEOUT_MINUTES` | `60` | Password reset link expiry in minutes. |
| `PASSWORD_RESET_FRONTEND_URL` | `http://localhost:5173/reset-password` | Frontend page receiving `?uid=...&token=...`. |

### HTTPS, Security & CORS

| Variable | Default | Notes |
| --- | --- | --- |
| `SECURE_SSL_REDIRECT` | `not DEBUG and not TESTING` | Redirects HTTP to HTTPS (`/health/` is exempt). |
| `SECURE_COOKIES` | `not DEBUG` | Sets `SESSION_COOKIE_SECURE` and `CSRF_COOKIE_SECURE`. |
| `SECURE_HSTS_SECONDS` | `0` | Enable only after HTTPS is verified (e.g., `31536000`). |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` | `False` | HSTS `includeSubDomains`. |
| `SECURE_HSTS_PRELOAD` | `False` | HSTS `preload`. |
| `USE_X_FORWARDED_PROTO` | `False` | Enable when behind a TLS-terminating reverse proxy. |
| `CSRF_TRUSTED_ORIGINS` | *(empty)* | Comma-separated trusted origins. |
| `CORS_ALLOWED_ORIGINS` | localhost `:3000`/`:5173` *(dev only)* | Comma-separated frontend origins. Credentials are disabled (token header auth). |
| `NUM_PROXIES` | *(unset)* | Number of reverse proxies in front of Django for DRF client IP detection. |

### Cache & Rate Limiting

Set `REDIS_URL` (e.g., `redis://host:6379/1`, with `uv add redis`) when running multiple workers so throttle counters are shared.

| Variable | Default | Scope |
| --- | --- | --- |
| `REDIS_URL` | *(unset → `LocMemCache`)* | Shared cache backend for throttling. |
| `THROTTLE_ANON` | `120/min` | Anonymous requests. |
| `THROTTLE_USER` | `600/min` | Authenticated requests. |
| `THROTTLE_LOGIN` | `10/min` | Login attempts per IP. |
| `THROTTLE_LOGIN_USER` | `5/min` | Login attempts per username. |
| `THROTTLE_REGISTER` | `10/hour` | Registrations per IP. |
| `THROTTLE_PAYMENT_INITIATE` | `10/hour` | Payment initiations per user. |
| `THROTTLE_PAYMENT_CALLBACK` | `120/min` | Gateway callbacks per IP. |
| `THROTTLE_PASSWORD_CHANGE` | `5/hour` | Password changes per user. |
| `THROTTLE_PASSWORD_FORGOT_IP` | `5/hour` | Reset requests per IP. |
| `THROTTLE_PASSWORD_FORGOT_EMAIL` | `3/hour` | Reset emails per address. |
| `THROTTLE_PASSWORD_RESET` | `10/hour` | Reset confirmations per IP. |

### Online Payments (SSLCommerz v4)

| Variable | Default | Notes |
| --- | --- | --- |
| `PAYMENTS_ENABLED` | `False` | Master toggle for online payments. |
| `SSLCOMMERZ_STORE_ID` | `""` | Required when `PAYMENTS_ENABLED=True`. |
| `SSLCOMMERZ_STORE_PASSWORD` | `""` | Required when `PAYMENTS_ENABLED=True`. |
| `SSLCOMMERZ_SANDBOX` | `True` | Switch to `False` for live payments. |
| `SSLCOMMERZ_TIMEOUT_SECONDS` | `20` | Read timeout for gateway HTTP calls. |
| `PAYMENT_PUBLIC_BASE_URL` | `http://localhost:8000` | Public backend URL for callbacks (HTTPS in prod). |
| `PAYMENT_FRONTEND_RESULT_URL` | `http://localhost:5173/payment/result` | Redirect target after payment returns. |
| `PAYMENT_ATTEMPT_EXPIRY_MINUTES` | `60` | Time before unpaid attempts are marked `EXPIRED`. |
| `PAYMENT_CUSTOMER_POSTCODE` | `1000` | Postcode sent to SSLCommerz (not collected on addresses). |

### Email

| Variable | Default |
| --- | --- |
| `EMAIL_BACKEND` | `django.core.mail.backends.console.EmailBackend` |
| `EMAIL_HOST` | `localhost` |
| `EMAIL_PORT` | `25` |
| `EMAIL_HOST_USER` | `""` |
| `EMAIL_HOST_PASSWORD` | `""` |
| `EMAIL_USE_TLS` | `False` |
| `DEFAULT_FROM_EMAIL` | `Dream Colors <no-reply@localhost>` |

> **Analytics timezone:** `analytics/services.py` reads the Django setting `ANALYTICS_TIME_ZONE` (defaulting to `"Asia/Dhaka"`). It is not currently mapped from an environment variable in `config/settings.py`.

---

## API Reference

Authenticate protected requests with the DRF token header:

```http
Authorization: Token <token>
```

List endpoints use page-number pagination (`page`, `page_size`, default `20`, max `100`).

### Health

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `GET` | `/health/` | Public | Liveness probe (no DB access). |
| `GET` | `/health/ready/` | Public | Readiness probe (`SELECT 1` on PostgreSQL; returns `503` on failure). |

### Users, Auth & Addresses (`/user/`)

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `POST` | `/user/register/` | Public | Register a `CUSTOMER` account (`role` is read-only). |
| `POST` | `/user/login/` | Public | Authenticate and receive `{token, expires_at, user_id, username}`. |
| `POST` | `/user/logout/` | Auth | Delete the current auth token. |
| `POST` | `/user/password/change/` | Auth | Change password, sign out other devices, return a fresh token. |
| `POST` | `/user/password/forgot/` | Public | Request a password-reset email (uniform response). |
| `POST` | `/user/password/reset/` | Public | Confirm password reset with `uid`, `token`, and `new_password`. |
| `GET`, `POST` | `/user/addresses/` | Auth | List or create the user's shipping addresses (`phone_number` required). |
| `GET`, `PUT`, `PATCH`, `DELETE` | `/user/addresses/<id>/` | Auth | Manage own address (`DELETE` returns `200` with remaining addresses). |
| `GET`, `POST` | `/user/admin/users/` | Admin read / Superuser write | List (`role`, `is_active`, `staff`, `search`, `ordering`) or create users. |
| `GET`, `PATCH` | `/user/admin/users/<id>/` | Admin read / Superuser write | View or partially update a user (`is_superuser`/`is_staff` not writable). |
| `POST` | `/user/admin/users/<id>/set-password/` | Superuser | Reset a user's password and force re-login. |
| `GET` | `/user/admin/users/<id>/audit/` | Admin | View account audit trail (`UserAuditLog`). |

### Catalogue, Images & Inventory (`/api/`)

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `GET`, `POST` | `/api/category/` | Public read / Admin write | List active categories (all for admins) or create. |
| `GET`, `PUT`, `PATCH`, `DELETE` | `/api/category/<id>/` | Public read / Admin write | Retrieve/update/delete (`409 Conflict` if referenced by products). |
| `GET`, `POST` | `/api/brand/` | Public read / Admin write | List active brands (all for admins) or create. |
| `GET`, `PUT`, `PATCH`, `DELETE` | `/api/brand/<id>/` | Public read / Admin write | Retrieve/update/delete a brand. |
| `GET` | `/api/products/` | Public | Active products in active categories. Supports `category`, `brand`, `search`, `ordering` (`price`, `created_at`, `name`). |
| `GET` | `/api/products/<id>/` | Public | Product detail with completed processed images. |
| `POST` | `/api/products/<id>/images/` | Admin | Upload and process a single image (`multipart/form-data`). |
| `POST` | `/api/products/<id>/images/bulk/` | Admin | Bulk upload up to 20 images under `images` (`207 Multi-Status`). |
| `DELETE` | `/api/images/<id>/` | Admin | Delete image & files; promotes another completed image if primary. |
| `POST` | `/api/images/<id>/retry/` | Admin | Retry processing a `FAILED` image using its stored original. |
| `PATCH` | `/api/images/<id>/primary/` | Admin | Mark a `COMPLETED` image as the product's primary image. |
| `GET` | `/api/admin/products/` | Admin | List all products. Supports `category`, `brand`, `is_active`, `unit_of_measure`, `in_stock`, `max_stock`, `search`, `ordering`. |
| `POST` | `/api/admin/products/create/` | Admin | Create a product (returns full detail including `ProductId`). |
| `GET` | `/api/admin/products/<product_id>/` | Admin | Retrieve product detail. |
| `PUT`, `PATCH` | `/api/admin/products/<product_id>/update/` | Admin | Update product fields. |
| `PUT`, `PATCH` | `/api/admin/products/<product_id>/status/` | Admin | Activate or deactivate a product. |
| `POST` | `/api/admin/products/<product_id>/stock-movements/` | Admin | Record a stock movement through `InventoryService`. |
| `GET` | `/api/admin/products/<product_id>/stock-history/` | Admin | Paginated `StockMovement` history. |

### Cart (`/api/cart/`)

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `GET`, `DELETE` | `/api/cart/` | Auth | Fetch the user's cart or clear all items. |
| `POST` | `/api/cart/items/` | Auth | Add a product and quantity to the cart. |
| `PATCH`, `DELETE` | `/api/cart/items/<item_id>/` | Auth | Update item quantity or remove the item. |

### Orders (`/api/orders/`)

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `POST` | `/api/orders/checkout/` | Auth | Place an order from cart (`address_id`, optional `cart_item_ids`, `payment_method`: `COD`/`ONLINE`, `customer_note`). |
| `GET` | `/api/orders/my/` | Auth | List the authenticated customer's orders (filter: `status`). |
| `GET` | `/api/orders/my/<id>/` | Auth | Order detail & timeline (owner-only; `404` otherwise). |
| `GET` | `/api/orders/admin/` | Admin | List all orders (filters: `status`, `payment_status`; `search`, `ordering`). |
| `GET` | `/api/orders/admin/<id>/` | Admin | Full order detail including customer info and internal notes. |
| `PATCH` | `/api/orders/admin/<id>/status/` | Admin | Transition order status (`note` required when cancelling). |
| `GET` | `/api/orders/admin/<id>/history/` | Admin | Order status change history. |
| `PATCH` | `/api/orders/admin/<id>/payment/` | Admin | Update `COD` payment status (`PAID` requires `DELIVERED`; `REFUNDED` requires `note`). Online orders must use the refund endpoint. |
| `GET` | `/api/orders/admin/<id>/payment/history/` | Admin | Order payment status history. |

### Payments (`/api/`)

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `POST` | `/api/payments/initiate/` | Auth | Create an SSLCommerz session for an order; returns `{payment_id, tran_id, status, amount, currency, redirect_url}`. |
| `GET` | `/api/payments/<tran_id>/` | Auth | Customer payment detail (owner-only; `404` otherwise). |
| `POST` | `/api/payments/sslcommerz/success/` | Public | Browser return callback; re-verifies with gateway and redirects to frontend result URL. |
| `POST` | `/api/payments/sslcommerz/fail/` | Public | Browser fail callback; re-verifies and redirects. |
| `POST` | `/api/payments/sslcommerz/cancel/` | Public | Browser cancel callback; re-verifies and redirects. |
| `POST` | `/api/payments/sslcommerz/ipn/` | Public | Server-to-server IPN; returns `503` if still pending so SSLCommerz retries. |
| `GET` | `/api/admin/payments/` | Admin | List payment attempts (filters: `status`, `order`, `review_required`, `provider`; `search`, `ordering`). |
| `GET` | `/api/admin/payments/<id>/` | Admin | Full payment detail with events and refunds. |
| `POST` | `/api/admin/payments/<id>/refund/` | Admin | Request a full refund (`reason` required). |
| `POST` | `/api/admin/payments/<id>/clear-review/` | Admin | Clear a risk-review hold (`note` required). |
| `POST` | `/api/admin/payments/<id>/sync/` | Admin | Refresh payment status directly from SSLCommerz. |
| `POST` | `/api/admin/refunds/<id>/sync/` | Admin | Refresh refund status directly from SSLCommerz. |

### Analytics (`/api/admin/analytics/`)

All analytics endpoints are read-only and require `IsAdminRole`. Decimal monetary/quantity values are serialized as strings. Date ranges (`from`, `to` as `YYYY-MM-DD`) are inclusive in store-local time (default: last 30 days; max 1,096 days).

| Method | Endpoint | Query Params | Description |
| --- | --- | --- | --- |
| `GET` | `/api/admin/analytics/overview/` | `from`, `to`, `threshold` | Orders, gross/net/collected/awaiting sales, new customers, previous-period % deltas, and attention counts. |
| `GET` | `/api/admin/analytics/sales/` | `from`, `to`, `interval` (`day`/`week`/`month`) | Time-series sales buckets (`day` limited to 366 days). |
| `GET` | `/api/admin/analytics/top-products/` | `from`, `to`, `metric` (`revenue`/`quantity`), `unit` (`PCS`/`GOJ`, required for `quantity`), `limit` (1–100, default 10) | Best-selling products ranked by item subtotals or unit quantity. |
| `GET` | `/api/admin/analytics/category-sales/` | `from`, `to` | Sales grouped by category (item subtotals). |
| `GET` | `/api/admin/analytics/inventory/` | `threshold` (default 5), `limit` (1–200, default 50) | Stock counts, retail inventory value, stock by unit, low-stock and out-of-stock lists. |

---

## Core Business Rules

### Order Lifecycle

```mermaid
flowchart LR
    PENDING --> CONFIRMED
    PENDING --> CANCELLED
    CONFIRMED --> PROCESSING
    CONFIRMED --> CANCELLED
    PROCESSING --> SHIPPED
    PROCESSING --> CANCELLED
    SHIPPED --> DELIVERED
    SHIPPED --> CANCELLED
```

- **Stock deduction** occurs only when transitioning to `CONFIRMED` (blocked if any payment on the order has `review_required=True`).
- **Auto-restock** occurs only when cancelling from `CONFIRMED` or `PROCESSING`, and only for items that have a recorded `SALE` movement. Cancelling a `SHIPPED` order requires a manual `RETURN` movement after inspection.
- **Cancellation** always requires a non-empty `note`.
- **Analytics "sales"** count orders in `CONFIRMED`, `PROCESSING`, `SHIPPED`, or `DELIVERED`.

### Stock Ledger Movement Types

| Type | Effect | Typical Use |
| --- | --- | --- |
| `RECEIPT` | `+ quantity` | Stock received from supplier |
| `RETURN` | `+ quantity` | Customer return after inspection |
| `RESTOCK` | `+ quantity` | Automatic reversal for cancelled unshipped order |
| `SALE` | `- quantity` | Automatic deduction on order confirmation (or off-site sale) |
| `DAMAGE` | `- quantity` | Damaged / unsellable stock |
| `ADJUSTMENT` | `= quantity` | Sets absolute stock balance during stocktake |

---

## Management Commands

### `audit_inventory`

Read-only consistency report comparing orders against the `StockMovement` ledger (never modifies data, and masks customer PII so output is safe to share):

```bash
uv run python manage.py audit_inventory
uv run python manage.py audit_inventory --order-id 42 --order-number DC-20261201-ABCDEF1234
```

Checks:
1. Committed orders missing a `SALE` stock deduction.
2. `SALE` or `RESTOCK` movements that do not match a confirmed order / deduction.
3. Products whose current `stock_quantity` or movement chain disagrees with the ledger.

### `reconcile_payments`

Checks unfinished SSLCommerz payments and refunds with the gateway to recover missed callbacks. Safe to run repeatedly on a cron schedule (every few minutes):

```bash
uv run python manage.py reconcile_payments --older-than-minutes 10 --max-age-days 7
```

---

## System Checks

Custom Django system checks run automatically with `manage.py check`:

| ID | Level | Condition |
| --- | --- | --- |
| `users.W001` | Warning | `PASSWORD_RESET_FRONTEND_URL` does not use `https://` when `DEBUG=False`. |
| `users.W002` | Warning | `EMAIL_BACKEND` is still the console backend when `DEBUG=False`. |
| `payments.E001` | Error | `PAYMENTS_ENABLED=True` without `SSLCOMMERZ_STORE_ID` or `SSLCOMMERZ_STORE_PASSWORD`. |
| `payments.W001` | Warning | `SSLCOMMERZ_SANDBOX=True` while `DEBUG=False`. |
| `payments.W002` | Warning | `PAYMENT_PUBLIC_BASE_URL` or `PAYMENT_FRONTEND_RESULT_URL` is not `https://` when `DEBUG=False`. |

*(In `manage.py test`, `payments.W001` and `payments.W002` are silenced because the test runner forces `DEBUG=False`.)*

---

## Testing & CI

The repository includes **653 tests** covering services, API permissions, concurrency/row-locking, ordering stability, settings hardening, image processing/validation, SSLCommerz callbacks over HTTP, refunds, reconciliation, and analytics.

Run the full test suite (requires PostgreSQL):

```bash
uv run python manage.py test
```

Run tests for a single app:

```bash
uv run python manage.py test products orders payments
```

**CI:** `.github/workflows/ci.yml` runs on every push and pull request to `main` and `master` using Ubuntu, Python 3.12, and a PostgreSQL 16 service container:
1. `uv sync --locked`
2. `uv run python manage.py check`
3. `uv run python manage.py migrate`
4. `uv run python manage.py test`

---

## License

No license file is currently included in this repository. All rights reserved by the repository owner unless stated otherwise.
