<div align="center">

# 🛒 Django Shop

**A full-featured online store built with Django — Persian (RTL) storefront, OTP login, Zarinpal payments, returns, PDF invoices and a REST API.**

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6.1-092E20?logo=django&logoColor=white)
![DRF](https://img.shields.io/badge/DRF-3.18-A30000)
![Bootstrap](https://img.shields.io/badge/Bootstrap-5%20RTL-7952B3?logo=bootstrap&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-database-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-compose-2496ED?logo=docker&logoColor=white)

</div>

---

## 📑 Table of Contents

- [✨ Features](#-features)
- [🧰 Tech Stack](#-tech-stack)
- [🗂️ Project Structure](#️-project-structure)
- [🐳 Getting Started (Docker)](#-getting-started-docker)
- [🧪 Testing](#-testing)
- [📱 OTP Login](#-otp-login)
- [💳 Payment (Zarinpal)](#-payment-zarinpal)
- [🔁 Return Requests](#-return-requests)
- [🎟️ Discount Codes](#️-discount-codes)
- [❤️ Favorites](#️-favorites)
- [🔌 REST API](#-rest-api)
- [🛡️ Security & Production Checklist](#️-security--production-checklist)
- [👤 Author](#-author)

---

## ✨ Features

| Area | What you get |
|---|---|
| 🛍️ **Storefront** | Product list & detail with gallery, categories, search, sorting, pagination, related products, discount badges |
| ⚡ **Filters** | AJAX price range and "in stock only" — combine freely, no page reload |
| ❤️ **Favorites** | Heart button on every product + a personal favorites page |
| 🧺 **Cart** | Session-based, sidebar mini-cart, live totals, stock limits respected |
| 🎟️ **Discount codes** | Applied in the cart and at checkout, recorded on the order |
| 👤 **Accounts** | Phone-number user model, **OTP login**, profile, address book with default address |
| 📦 **Orders** | Order history, status management, **Persian PDF invoice** |
| 🔁 **Returns** | Within 3 days, with a reason and up to 5 photos |
| 💳 **Payments** | Zarinpal (sandbox & live), stock updated only after a verified payment, inside a DB transaction |
| 🔌 **REST API** | Products, discounts, users, orders — custom permissions and pagination |
| 🛠️ **Admin** | Products, orders, return approvals (with photos and notes), discount codes |
| 🎨 **UI** | Bootstrap 5 RTL served locally (no CDN), Vazirmatn font, custom 404/500, toasts, responsive |

---

## 🧰 Tech Stack

| Layer | Technology |
|---|---|
| 🐍 Language | Python 3.12+ |
| 🌐 Framework | Django 6.1 |
| 🔗 API | Django REST Framework 3.18 |
| 🗄️ Database | PostgreSQL (via `psycopg`) |
| 🐳 Containers | Docker & Docker Compose |
| 🖼️ Images | Pillow |
| 💳 Payment | Zarinpal (via `requests`) |
| 📱 SMS | Kavenegar (code included, see [OTP Login](#-otp-login)) |
| 📄 PDF / Excel | ReportLab, arabic-reshaper, python-bidi / OpenPyXL |
| 🧪 Dev tools | django-extensions |
| 🎨 Frontend | Bootstrap 5 RTL, Bootstrap Icons, vanilla JavaScript (`fetch`) |

---

## 🗂️ Project Structure

```text
django-shop/
├── account/          # Custom user, OTP login, profile, addresses
├── api/              # Django REST Framework API
├── cart/             # Session cart, mini-cart, coupon, context processor
├── orders/           # Orders, payment, invoices, returns, coupons
├── shop/             # Products, categories, filters, favorites, templates
├── django_shop/      # Settings and root URLs
├── static/           # Vendor assets (Bootstrap, icons) and fonts
├── templates/        # Global templates (404, 500)
├── images/           # Uploaded media (git-ignored)
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── manage.py
└── requirements.txt
```

---

## 🐳 Getting Started (Docker)

**Requirements:** [Docker](https://docs.docker.com/get-docker/) with Compose, and Git.

```bash
git clone https://github.com/ShahabCode/django-shop.git
cd django-shop
docker compose up -d --build
```

The first start builds the image, creates the PostgreSQL database and runs `migrate` automatically.

| Step | Command |
|---|---|
| 👑 Create an admin | `docker compose exec web python manage.py createsuperuser` |
| 📜 View logs (OTP codes) | `docker compose logs -f web` |
| ⏹️ Stop | `docker compose down` |
| 🗑️ Stop and delete the database | `docker compose down -v` |

| Page | URL |
|---|---|
| 🏠 Storefront | http://127.0.0.1:8001/ |
| 🛠️ Admin panel | http://127.0.0.1:8001/admin/ |

> 📞 The login field is the **phone number** — use an 11-digit mobile number such as `09123456789`.

**How the setup works**

| Part | Detail |
|---|---|
| `db` service | PostgreSQL with a **named volume**, so data survives restarts; `web` waits for its healthcheck |
| `web` service | Runs `migrate`, then Django's development server on port 8000 inside the container |
| Port mapping | `8001:8000` (host → container) |
| Code mount | The project folder is mounted into the container, so code changes reload instantly |
| Configuration | Database settings come from `POSTGRES_*` environment variables in `docker-compose.yml` |

> 🧪 This setup is meant for **demo / development** (`runserver`), not production.

**Move existing data** (e.g. from an old SQLite database)

```bash
# 1. export, from the old setup
python -X utf8 manage.py dumpdata --natural-foreign --natural-primary \
  --exclude contenttypes --exclude auth.permission \
  --exclude admin.logentry --exclude sessions -o data.json

# 2. import, into the running containers
docker compose exec web python manage.py loaddata data.json
```

> ⚠️ `data.json` contains phone numbers and password hashes — never commit it.

---

## 🧪 Testing

The project has **389 automated tests** (Django `TestCase` + DRF `APITestCase`), one `tests.py` per app.

```bash
python manage.py test                 # run everything
python manage.py test orders          # run one app
python manage.py test --keepdb --parallel   # faster re-runs
```

| App | What is covered |
|---|---|
| 👤 `account` | User manager, address default logic, forms and phone validation, register/login/logout, OTP flow (expiry, 5-attempt limit, inactive users), profile |
| 🛍️ `shop` | Models and discount signal, product list filters / sorting / pagination (AJAX partial), detail page, favorites toggle, template tags, context processor |
| 🧺 `cart` | Cart class (quantity limits, post-price tiers, coupon discount), add / update / remove endpoints |
| 📦 `orders` | Order totals and return rules, checkout form, order creation, **Zarinpal request and verify (mocked)**, double-callback safety, PDF invoice, return requests with image validation, discount codes, admin actions and Excel export |
| 🔌 `api` | Product / user / order endpoints, permission classes, registration security (cannot register as staff), serializers |

> 🔒 External services (Zarinpal, SMS) are **mocked**, so the tests run offline and never charge or send anything.

---

## 📱 OTP Login

| Step | What happens |
|---|---|
| 1 | Enter the phone number |
| 2 | A 6-digit code is generated |
| 3 | Enter the code to sign in — new numbers are registered automatically |

| Rule | Value |
|---|---|
| ⏱️ Code lifetime | 2 minutes |
| 🔢 Wrong attempts | max 5 |
| 🔒 Password | OTP users get an unusable password |

### 📟 Where do I find the code?

The SMS panel (Kavenegar) is a **paid service and its plan has expired**, so SMS sending is not active. The Kavenegar integration code is still in the project; for now the code is **printed in the server log**:

```bash
docker compose logs -f web
```

Request a code on the login page, then read it from this log (`-f` follows the log live, `Ctrl+C` to exit).

---

## 💳 Payment (Zarinpal)

| Step | What happens |
|---|---|
| 1 | The customer places an order |
| 2 | A payment request is sent to Zarinpal |
| 3 | The customer is redirected to the gateway |
| 4 | Zarinpal calls back and the payment is **verified** on the server |
| 5 | Transaction saved, order marked paid, stock reduced — **one DB transaction** |

Both **sandbox** and **live** endpoints are supported. The gateway is charged the **discounted** amount.

---

## 🔁 Return Requests

| Rule | Value |
|---|---|
| ✅ Eligible orders | Paid orders only |
| ⏳ Time window | 3 days from placing the order |
| 📝 Reason | Required, at least 10 characters |
| 📷 Photos | Up to 5, each up to 2 MB, validated as real images |
| 🚫 Limit | One active request per item |
| 🛠️ Review | Staff approve or reject in admin, with a note shown to the customer |

---

## 🎟️ Discount Codes

| Topic | Behavior |
|---|---|
| 🔑 Entering | Customer types a code and presses **Apply**; codes are case-insensitive |
| ✅ Valid when | The code is **active** and now is inside its **validity period** (re-checked when the order is created) |
| 💸 Amount | A **percentage of the items total** — shipping is not discounted |
| 🧠 Session | Only the coupon's `id` is stored; the server re-reads it from the database on every request |
| 🧾 Order | The coupon and its percentage are **copied onto the order**, so later edits never change past orders |

---

## ❤️ Favorites

| Topic | Behavior |
|---|---|
| ❤️ Toggle | Heart button on cards and detail pages (AJAX) |
| 📋 Page | Lists all favorites; removing an item takes it off instantly |
| 🔢 Counter | The user menu shows the number of favorites |
| 🔒 Anonymous | Asked to sign in |
| 🧱 Integrity | Unique constraint prevents duplicates per user and product |

---

## 🔌 REST API

| Endpoint group | Notes |
|---|---|
| 📦 Products & discounts | Listing and details |
| 👥 Users | Registration and listing |
| 🧾 Orders | List and detail |

Authentication, custom permission classes and pagination are included. The API is optional and designed for future clients such as a mobile app.

---

## 🛡️ Security & Production Checklist

This project is built for learning and portfolio purposes. Before deploying it publicly:

- [ ] Set `DEBUG = False` and configure `ALLOWED_HOSTS`
- [ ] Generate a **new** `SECRET_KEY`
- [ ] Move secrets (secret key, Zarinpal merchant ID, Kavenegar API key, database password) to **environment variables**
- [ ] Use the production Zarinpal endpoints and callback URL
- [ ] Enable real SMS sending, **stop logging OTP codes**, and add request throttling
- [ ] Replace `runserver` with a production server (e.g. Gunicorn behind Nginx)
- [ ] Enable HTTPS and secure cookies
- [ ] Configure media storage
- [ ] Run `python manage.py check --deploy`

---

## 👤 Author

**Shahab** — aspiring backend developer

🔗 GitHub: [@ShahabCode](https://github.com/ShahabCode)

---

<div align="center">

⭐ If you find this project useful, consider giving it a star.

</div>
