# Putting CHAYAKADA online (production guide)

Read this once fully before you start. Do the steps in order.
**Never use `DEBUG=1` or the SQLite test file for real customers.**

## 0. What you need
- A **domain name** (for example `chaya.yourname.in`) that you can point to a server.
- A **small Linux server (VPS)** running Ubuntu 22.04 or 24.04 with 1-2 GB RAM and a public IP address.
  (Any provider works. Choose a data centre close to Kerala, for example Mumbai/Chennai.)
- About 1-2 hours the first time.
- For each shop that wants online payment: that shop's own Razorpay account (see section 9).

> **മലയാളത്തിൽ ചുരുക്കം:** ഒരു ഡൊമെയ്ൻ, ഒരു ചെറിയ ലിനക്സ് സെർവർ (VPS) വാങ്ങുക. താഴെയുള്ള ഘട്ടങ്ങൾ ക്രമത്തിൽ ചെയ്യുക.
> ഡാറ്റാബേസ് PostgreSQL ഉപയോഗിക്കുക, HTTPS നിർബന്ധം, `.env` ഫയൽ ആർക്കും കൊടുക്കരുത്, ദിവസവും ബാക്കപ്പ് എടുക്കുക.

## 1. Prepare the server
Log in to the server (`ssh root@YOUR_SERVER_IP`) and run:

```bash
apt update && apt upgrade -y
apt install -y python3-venv python3-dev build-essential nginx postgresql ufw certbot python3-certbot-nginx
adduser --disabled-password --gecos "" chayakada
mkdir -p /srv/chayakada && chown chayakada:www-data /srv/chayakada
```

Firewall (only SSH and web):
```bash
ufw allow OpenSSH && ufw allow "Nginx Full" && ufw --force enable
```

## 2. Create the database (PostgreSQL)
```bash
sudo -u postgres psql -c "CREATE USER chayakada WITH PASSWORD 'CHOOSE-A-LONG-DB-PASSWORD';"
sudo -u postgres psql -c "CREATE DATABASE chayakada OWNER chayakada;"
```

## 3. Upload the project and install
Copy the project folder to the server as `/srv/chayakada/app` (use `scp`, SFTP or `git`). Then:

```bash
sudo -u chayakada python3 -m venv /srv/chayakada/venv
sudo -u chayakada /srv/chayakada/venv/bin/pip install -r /srv/chayakada/app/requirements-prod.txt
```

## 4. Configure (`.env`)
```bash
cd /srv/chayakada/app
sudo -u chayakada cp .env.production.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(64))"     # copy this into SECRET_KEY
sudo -u chayakada nano .env
chmod 600 .env
```
Set at least: `SECRET_KEY`, `ALLOWED_HOSTS` (your domain), `SITE_URL` (`https://your-domain`),
`DATABASE_URL` (the DB password from step 2). Keep `DEBUG=0` and `TRUST_PROXY=1`.
The site **refuses to start** with a weak or missing `SECRET_KEY`. That is on purpose.

## 5. Create tables, static files, and the Main Admin
```bash
cd /srv/chayakada/app
sudo -u chayakada bash -c 'set -a; . ./.env; set +a; /srv/chayakada/venv/bin/python manage.py migrate'
sudo -u chayakada bash -c 'set -a; . ./.env; set +a; /srv/chayakada/venv/bin/python manage.py collectstatic --noinput'
sudo -u chayakada bash -c 'set -a; . ./.env; set +a; /srv/chayakada/venv/bin/python manage.py createsuperuser'
```
The superuser you create is the **Main Admin** (you). Use a long password that you do not use anywhere else.

## 6. Run the app as a service
```bash
cp deploy/chayakada.service /etc/systemd/system/chayakada.service
systemctl daemon-reload && systemctl enable --now chayakada
systemctl status chayakada          # must say "active (running)"
```
Logs any time: `journalctl -u chayakada -f`

## 7. nginx and HTTPS
```bash
cp deploy/nginx.conf.example /etc/nginx/sites-available/chayakada
nano /etc/nginx/sites-available/chayakada        # replace chaya.example.com with your domain
ln -s /etc/nginx/sites-available/chayakada /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d your-domain.in                # free HTTPS certificate, renews itself
```
Point your domain's DNS **A record** to the server IP *before* running certbot.
Then open `https://your-domain.in/login/`.

Quick checks: `https://your-domain.in/admin/` must give **404** (the built-in admin has a private address, see
Main Admin > System). `http://` must redirect to `https://`.

## 8. First setup inside the app
1. Log in as the Main Admin. Open **Shops**, create the first real shop (owner username + strong password).
2. Give the owner: login page address, username, password. Ask them to change the password in Settings.
3. The owner sets menu prices/stock, adds tables, prints the QR codes (QR links use `SITE_URL`).
4. Scan a QR with a real phone, place an order, confirm it appears on the owner's Orders page.

## 9. Online payment (each shop, its own Razorpay account)
Customer money goes **directly to the shop's own Razorpay account**. The platform never holds it.

For each shop:
1. The owner creates a Razorpay account and completes KYC (Razorpay's rules).
2. In Razorpay Dashboard > Account & Settings > API Keys, create **Test** keys first.
3. Owner: Settings > Online payments > paste Key ID and Key Secret > Save > **Check my keys**.
4. In Razorpay Dashboard > Webhooks > add the **Webhook address** shown in Settings, event `payment.captured`,
   choose a secret, paste the same secret into Settings > Webhook secret > Save.
5. Place a test order and pay with Razorpay's test UPI/card. The bill must close by itself and show in Reports
   as "UPI · gateway verified".
6. Only when this works: replace with **Live** keys (rzp_live_...) and test once with a real small amount.

Shops without Razorpay can use their own **UPI ID** (Settings). The customer pays in their UPI app and the owner
confirms after seeing the money in *their own* UPI app. Reports show it separately as "owner confirmed".

Important: this code has been tested with simulated Razorpay replies (signature checks, wrong amounts, repeated
webhooks, cross-shop keys). It has **not** been run against Razorpay's real servers by the author. Do step 5
with test keys before trusting it with money.

If you ever change `SECRET_KEY`, saved payment keys become unreadable and every owner must enter them again.

## 10. Backups (do this on day one)
Daily database backup (PostgreSQL) and uploads:
```bash
sudo -u postgres pg_dump chayakada | gzip > /srv/backups/chayakada-$(date +%F).sql.gz
tar czf /srv/backups/media-$(date +%F).tar.gz -C /srv/chayakada/app media
```
Put those two lines in a script and run it from `crontab -e` every night, keep 14 days, and **copy backups to
another place** (another server or cloud storage). A backup on the same disk is not safe.

Restore (practice this once on a spare server): create an empty database, then
`gunzip -c chayakada-DATE.sql.gz | sudo -u postgres psql chayakada`, unpack the media archive, restart.

If you stay on SQLite (small start): Main Admin > System > "Create backup now", or `python manage.py backup_db`.

## 11. Updating to a newer version safely
1. Make a backup (section 10).
2. Upload the new project files over the old ones (keep `.env`, `media`, and never delete the database).
3. `pip install -r requirements-prod.txt`, then `migrate`, then `collectstatic --noinput`.
4. `systemctl restart chayakada` and check `https://your-domain.in/login/`.

## 12. Moving existing SQLite data to PostgreSQL (only if you already have real data)
Untested by the author: try it on a copy first.
```bash
# on the old setup
python manage.py dumpdata --natural-foreign --natural-primary -e contenttypes -e auth.permission -e sessions --indent 2 > data.json
# on the new PostgreSQL setup, after "migrate"
python manage.py loaddata data.json
```

## 13. Security checklist
- [ ] `DEBUG=0`, long random `SECRET_KEY`, correct `ALLOWED_HOSTS` and `SITE_URL`
- [ ] HTTPS works, `http://` redirects, `/admin/` returns 404
- [ ] Main Admin password is long and unique; owners changed their first password
- [ ] `.env` readable only by the app user (`chmod 600`), never emailed or shared
- [ ] Firewall on (only SSH + web), server updated regularly (`apt update && apt upgrade`)
- [ ] Backups run every night AND were restored successfully at least once
- [ ] Razorpay: webhook secret set, test payment succeeded, then live keys
- [ ] Customer chat stays OFF unless the owner wants it; photos in chat stay OFF unless the owner can watch reports

## 14. What this guide / the app does NOT give you
- No protection against large denial-of-service attacks (use a CDN/WAF such as Cloudflare if needed).
- No two-factor login for owners or the Main Admin.
- The simple rate limiter counts per worker unless you set `REDIS_URL`.
- No independent security audit or penetration test has been done.
- Collecting customers' messages/photos or delivery details may carry legal duties (data protection law).
  Ask a lawyer before you offer it widely.
