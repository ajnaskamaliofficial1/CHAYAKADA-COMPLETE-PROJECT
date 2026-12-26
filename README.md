# CHAYAKADA: multi-shop tea shop QR ordering and management

One website, many independent tea shops. Customers scan a table QR code and order; owners run their shop;
you (the Main Admin) add and manage shops. Every shop's data is separate.

* **Customer** (`/chaya.html?shop=SLUG&table=N`): menu, cart, order, bill, order status, pay (cash / online / UPI), Malayalam + English
* **Owner** (`/owner/`): live orders and billing, menu and stock, tables and QR codes, sales and stock reports,
  expenses, settings (logo, hours, open/closed, staff, payments, chat), Chaya assistant (tea cartoon, with voice)
* **Main Admin** (`/main-admin/`): create/stop shops, owner accounts and password resets, comparison reports,
  audit log, system status, database backup

Built with Python 3 and Django. Works on Windows, Linux and macOS.

---

## 1. Install (first time) / ഇൻസ്റ്റാൾ

You need **Python 3.11 or newer** (https://www.python.org).
Open a terminal **inside the folder that contains `manage.py`**.
(Windows: open the folder, click the address bar, type `cmd`, press Enter. Do not double-click `.bat` files:
Windows may block them.)

### Windows (CMD)
```
python -m venv venv
venv\Scripts\activate
python -m pip install -r requirements.txt
copy .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

### Linux / macOS
```
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

* Use `python -m pip`, not `pip` (some Windows PCs block `pip.exe`).
* If you skip the virtual environment, everything still works; just skip the two `venv` lines.
* `copy .env.example .env` is needed once per copy of the project. Without it the site refuses to start
  ("SECRET_KEY is not set"). That is a safety feature.
* **Next times:** `venv\Scripts\activate`, then `python manage.py runserver`. Stop with `Ctrl + C`.
* Open http://127.0.0.1:8000/login/

### The Main Admin account
`createsuperuser` makes the **Main Admin** (you). After logging in at `/login/` you land on `/main-admin/`.
Forgot a password: `python manage.py changepassword USERNAME`.

### Using data from an older version
Copy your old `db.sqlite3` and `media` folder into this folder **before** `python manage.py migrate`.
Migrations only add or repair; they never delete your data. (A brand-new install has no `db.sqlite3`; it is
created by `migrate`.)

---

## 2. Create shops and owners (Main Admin)
1. Log in as the Main Admin, open **Shops** (`/main-admin/shops/`).
2. Fill: shop name, owner username, owner password (8+ characters), number of tables. Keep "starter menu" ticked.
3. Press **Create shop**. A box shows exactly what to give the owner: login address, username, password, customer link.
4. The owner logs in, adds **stock** to menu items (items with stock 0 show as "Not available"), prints QR codes
   (**Tables & QR**), and changes the password (**Settings**).

Each shop has its own menu, tables, bills, orders, expenses, staff, payment keys and reports. An owner can never see
or change another shop's data. Deactivating a shop in **Shops** stops customer orders and the owner's login at once
(data is kept).

Want to try quickly? `python manage.py demo_shop` creates "Demo Chaya Kada" with stocked menu, 5 tables and an owner
account (password printed once).

---

## 3. Try everything (test checklist)

**Customer**
1. Open `/chaya.html?shop=demo-chaya-kada&table=1` (use your shop's slug; Main Admin > Shops shows the link).
2. Add items with `+`, press the Order button, **Place order**. Press it twice quickly: only one order is created.
3. Press **My orders**: status, time, bill. Order again: it joins the same bill.
4. Nothing on this page links to any admin area.

**Owner** (`/login/`)
1. **Orders** (`/staff/`): the order appears with "TABLE 1" and a sound. Press Start Preparing, Served.
2. **Paid - Cash** closes the bill. **UPI received** is for owner-confirmed UPI only (see payments below).
3. **Menu**: add/edit items, upload a photo, set stock. **Tables & QR**: add a table, download a QR (PNG) or all (ZIP).
4. **Reports**: today / 7 days / month / custom dates, CSV, print. **Expenses**: add and see it in reports (profit is an *estimate*).
5. **Settings**: logo, hours, open/closed (closed = customers cannot order), staff accounts, password.
6. **Dashboard**: ask the tea cartoon "ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?" (see section 5).

**Main Admin** (`/main-admin/`): create a second shop, log in as its owner in a private window and confirm the two
shops cannot see each other's data; use Reports (comparison), Audit log, System > "Create backup now".

**Automatic tests** (about 2 minutes): `python manage.py test orders`. They cover order/billing rules, shop isolation,
payments and signatures, rate limits, reports, assistant, chat and access control.

---

## 4. Online payments
Each shop uses **its own Razorpay account**, so customer money goes straight to that shop; this software never holds money.
* Owner: Settings > Online payments. Start with Razorpay **test keys**. Full steps: `deploy/DEPLOY.md` section 9.
* The amount is always calculated by the server. A payment counts only after Razorpay's signature is verified
  (checkout signature or signed webhook). Clicking "I paid" never marks anything paid.
* **UPI ID option:** shop enters its own UPI ID; customer pays in their UPI app and types the last 4 digits of the
  reference; the owner presses "UPI received" only after seeing the money in their own UPI app. Reports keep
  "gateway verified" and "owner confirmed" separate.
* Cash is always available. Open bills are never counted as sales.

**Keys you will need later (nothing is needed to run the tests or the demo):** a Razorpay account per shop that wants
online payment (Key ID, Key Secret, Webhook secret). Nothing else.

## 5. Chaya assistant (owner dashboard)
Ask in Malayalam, English or Manglish. It answers **only from that shop's own records**:
📊 = recorded figure, 💡 = estimate/suggestion, ℹ️ = note. It says so when there is not enough history (tomorrow's
estimates need about 3+ days of orders). It uses rules, not an outside AI service, so it understands the question
types shown by its buttons. **Voice:** the "Voice" button reads answers aloud using the voices installed on the
device. If the device has no Malayalam voice, Malayalam answers stay silent (English still speaks).
For litres of milk, set "Milk per cup of tea (ml)" in Settings.

## 6. Customer chat between tables (OFF by default)
Owner switches it on in Settings. Customers pick Friends / Single / Family; others see only table number and label.
Family tables only see and chat with family tables. A chat starts only after the other table accepts; anyone can end,
block or report. Photos are a separate switch (off), re-encoded without location data, blurred until tapped.
Everything is deleted after 6 hours (`python manage.py purge_chat`). It cannot guarantee safety: read `deploy/DEPLOY.md`
sections 13 and 14 before enabling it in a real shop.

---

## 7. Security summary
* Owner/admin areas need login and the right role; owners are locked to their own shop (tested).
* Login lockout after 5 wrong passwords (15 minutes); rate limits on orders, payments, chat.
* Passwords hashed, password rules enforced; payment secrets encrypted in the database and never shown again.
* CSRF protection on owner/admin actions; clickjacking protection; secure cookies, HTTPS redirect and HSTS when `DEBUG=0`.
* Weak or missing `SECRET_KEY` stops the site from starting when `DEBUG=0`.
* Django's built-in admin is moved to a private address (shown in Main Admin > System).
* Uploaded images are validated and re-encoded; chat photos are private.
* Audit log of important actions (Main Admin > Audit log).

## 8. Going live
Follow **`deploy/DEPLOY.md`** (server, PostgreSQL, HTTPS, backups, updates). Server files are in `deploy/`.
Do **not** run real shops with `DEBUG=1` or on your own PC.

## 9. Backups
`python manage.py backup_db` (SQLite) or Main Admin > System. For PostgreSQL use `pg_dump` (see DEPLOY.md).

## 10. Honest limits
* Not tested against Razorpay's real servers or on PostgreSQL by the author: test with Razorpay test keys and a copy of your data first.
* Not independently security-audited. No two-factor login. No protection from large DDoS attacks.
* Chat and delivery details are personal data: check your legal duties.
* Fonts (Anton, Plus Jakarta Sans, Noto Sans Malayalam) are included under the SIL Open Font License.

## 11. Folder map
```
manage.py            start/management commands
chayakada/           settings, URLs
orders/              the app: models, views, assistant, payments, chat, templates, static files, tests
frontend/chaya.html  the customer page (with the tea cartoon)
deploy/              DEPLOY.md, nginx, systemd, gunicorn files
requirements.txt     what to install (requirements-prod.txt adds PostgreSQL/Redis for a live site)
.env.example         settings template for your own PC;  .env.production.example for the live server
```
