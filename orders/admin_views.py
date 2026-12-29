"""Main Admin (platform owner). Superusers only.

The Main Admin can see and manage every shop. Ordinary owners can never reach
anything under /main-admin/ (every view checks is_superuser).
"""
import csv
import io
import json
import re
import secrets
import shutil
import sqlite3
import sys
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

import django
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .audit import audit
from .models import (
    AuditLog, Bill, MenuItem, Order, Shop, ShopMembership, Table,
)
from .services import RangeError, build_report, dashboard_summary, parse_range

User = get_user_model()
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,30}$")

# Starter menu copied into a NEW shop (stock starts at 0; owner sets prices/stock)
STARTER_MENU = [
    ("Kadakk Chaya (കടുപ്പൻ)", "Chaya", 10),
    ("Elakka Chaya (ഏലക്ക)", "Chaya", 15),
    ("Inji Chaya (ഇഞ്ചി)", "Chaya", 15),
    ("Masala Chai", "Chaya", 20),
    ("Sulaimani (സുലൈമാനി)", "Chaya", 15),
    ("Pazhampori (പഴംപൊരി)", "Snacks", 12),
    ("Uzhunnuvada (ഉഴുന്നുവട)", "Snacks", 10),
    ("Parippuvada (പരിപ്പുവട)", "Snacks", 10),
    ("Unnakaya (ഉന്നക്കായ)", "Snacks", 15),
    ("Samosa", "Snacks", 12),
    ("Banana Chips", "Snacks", 20),
]


# ----------------------------------------------------------------
# access
# ----------------------------------------------------------------

def superuser_only(api=False):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if api:
                    return JsonResponse({"error": "Login required"}, status=401)
                return redirect("/login/")
            if not (request.user.is_superuser and request.user.is_active):
                if api:
                    return JsonResponse({"error": "Main Admin only"}, status=403)
                return HttpResponse("Main Admin only", status=403)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def _err(message, status=400):
    return JsonResponse({"error": message}, status=status)


def _json(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _page(template):
    @superuser_only(api=False)
    @ensure_csrf_cookie
    def view(request):
        return render(request, template, {"site_url": settings.SITE_URL})
    return view


overview_page = _page("orders/admin_overview.html")
shops_page = _page("orders/admin_shops.html")
reports_page = _page("orders/admin_reports.html")
audit_page = _page("orders/admin_audit.html")
system_page = _page("orders/admin_system.html")


# ----------------------------------------------------------------
# helpers
# ----------------------------------------------------------------

def _customer_link(shop, table=1):
    return f"{settings.SITE_URL.rstrip('/')}/chaya.html?shop={shop.slug}&table={table}"


def _unique_slug(name):
    base = slugify(name) or "shop"
    slug, n = base, 1
    while Shop.objects.filter(slug=slug).exists():
        slug = f"{base}-{n}"
        n += 1
    return slug


def _check_new_user(username, password):
    if not USERNAME_RE.match(username or ""):
        raise ValueError("Username: 3-30 letters, numbers, . _ - @")
    if User.objects.filter(username__iexact=username).exists():
        raise ValueError("That username is already taken")
    try:
        validate_password(password or "")
    except ValidationError as exc:
        raise ValueError(" ".join(exc.messages))


def _shop_row(shop, today, month_start):
    t = build_report(shop, today, today, daily_rows=False)
    m = build_report(shop, month_start, today, daily_rows=False)
    summary = dashboard_summary(shop)
    members = list(shop.memberships.select_related("user"))
    return {
        "id": shop.id,
        "name": shop.name,
        "slug": shop.slug,
        "active": shop.is_active,
        "is_open": shop.is_open,
        "address": shop.address,
        "phone": shop.phone,
        "created": shop.created_at.date().isoformat(),
        "owners": [
            {"user_id": x.user_id, "username": x.user.username,
             "role": x.role, "active": x.user.is_active}
            for x in members
        ],
        "tables": shop.tables.filter(is_active=True).count(),
        "menu_items": shop.menu_items.count(),
        "sales_today": t["sales"]["collected"],
        "orders_today": t["orders"]["count"],
        "sales_month": m["sales"]["collected"],
        "open_bills": summary["open_bills"],
        "low_stock": len(summary["low_stock"]),
        "customer_link": _customer_link(shop),
        "login_link": settings.SITE_URL.rstrip("/") + "/login/",
    }


# ----------------------------------------------------------------
# overview
# ----------------------------------------------------------------

@superuser_only(api=True)
def api_overview(request):
    today = timezone.localdate()
    month_start = today.replace(day=1)
    shops = list(Shop.objects.all().order_by("name"))
    rows = [_shop_row(s, today, month_start) for s in shops]

    all_time_start = date(2000, 1, 1)
    total_sales = total_orders = 0
    for s in shops:
        r = build_report(s, all_time_start, today, daily_rows=False)
        total_sales += r["sales"]["collected"]
        total_orders += r["orders"]["count"]

    owner_users = ShopMembership.objects.filter(role="owner").values("user").distinct().count()
    staff_users = ShopMembership.objects.filter(role="staff").values("user").distinct().count()

    return JsonResponse({
        "total_shops": len(shops),
        "active_shops": sum(1 for s in shops if s.is_active),
        "inactive_shops": sum(1 for s in shops if not s.is_active),
        "owners": owner_users,
        "staff": staff_users,
        "total_orders": total_orders,
        "total_sales": total_sales,
        "sales_today": sum(r["sales_today"] for r in rows),
        "orders_today": sum(r["orders_today"] for r in rows),
        "sales_month": sum(r["sales_month"] for r in rows),
        "shops": rows,
        "note": "Customer accounts do not exist: customers order by QR without signing up.",
    })


# ----------------------------------------------------------------
# shops
# ----------------------------------------------------------------

@superuser_only(api=True)
@require_http_methods(["GET", "POST"])
def api_shops(request):

    today = timezone.localdate()
    month_start = today.replace(day=1)

    if request.method == "GET":
        shops = Shop.objects.all().order_by("name")
        return JsonResponse({"shops": [_shop_row(s, today, month_start) for s in shops]})

    data = _json(request)
    if data is None:
        return _err("Invalid JSON")

    name = str(data.get("name", "")).strip()
    username = str(data.get("owner_username", "")).strip()
    password = str(data.get("owner_password", ""))
    try:
        tables = int(data.get("tables", 5) or 0)
    except (TypeError, ValueError):
        return _err("Number of tables must be a number")

    if not name or len(name) > 150:
        return _err("Shop name is required (max 150 characters)")
    if not 0 <= tables <= 100:
        return _err("Tables must be between 0 and 100")
    try:
        _check_new_user(username, password)
    except ValueError as exc:
        return _err(str(exc))

    with transaction.atomic():
        owner = User.objects.create_user(username=username, password=password)
        shop = Shop.objects.create(
            name=name, slug=_unique_slug(name), created_by=owner,
            address=str(data.get("address", "")).strip()[:400],
            phone=str(data.get("phone", "")).strip()[:20],
        )
        ShopMembership.objects.create(shop=shop, user=owner, role=ShopMembership.Role.OWNER)
        Table.objects.bulk_create([Table(shop=shop, number=n) for n in range(1, tables + 1)])
        if data.get("starter_menu", False):
            MenuItem.objects.bulk_create([
                MenuItem(shop=shop, name=n, category=c, price=p, stock=0)
                for n, c, p in STARTER_MENU
            ])

    audit(request, shop, "shop_created", f"{shop.name} / owner {username}")
    return JsonResponse(_shop_row(shop, today, month_start), status=201)


@superuser_only(api=True)
@require_http_methods(["PATCH"])
def api_shop_item(request, shop_id):
    shop = Shop.objects.filter(id=shop_id).first()
    if not shop:
        return _err("Shop not found", 404)
    data = _json(request)
    if data is None:
        return _err("Invalid JSON")

    if "name" in data:
        name = str(data["name"]).strip()
        if not name or len(name) > 150:
            return _err("Shop name is required (max 150 characters)")
        shop.name = name
    if "address" in data:
        shop.address = str(data["address"]).strip()[:400]
    if "phone" in data:
        shop.phone = str(data["phone"]).strip()[:20]
    if "active" in data:
        shop.is_active = bool(data["active"])

    shop.save()
    audit(request, shop, "shop_edited_by_admin",
          f"active={shop.is_active} name={shop.name}")
    today = timezone.localdate()
    return JsonResponse(_shop_row(shop, today, today.replace(day=1)))


@superuser_only(api=True)
@require_http_methods(["POST"])
def api_shop_add_owner(request, shop_id):
    shop = Shop.objects.filter(id=shop_id).first()
    if not shop:
        return _err("Shop not found", 404)
    data = _json(request)
    if data is None:
        return _err("Invalid JSON")
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    role = ShopMembership.Role.OWNER if data.get("role") == "owner" else ShopMembership.Role.STAFF
    try:
        _check_new_user(username, password)
    except ValueError as exc:
        return _err(str(exc))
    with transaction.atomic():
        user = User.objects.create_user(username=username, password=password)
        ShopMembership.objects.create(shop=shop, user=user, role=role)
    audit(request, shop, "account_created_by_admin", f"{username} ({role})")
    return JsonResponse({"ok": True, "username": username}, status=201)


# ----------------------------------------------------------------
# user accounts
# ----------------------------------------------------------------

def _shop_user(user_id):
    """A shop account (never a superuser)."""
    user = User.objects.filter(id=user_id, is_superuser=False).first()
    if not user or not user.shop_memberships.exists():
        return None
    return user


@superuser_only(api=True)
@require_http_methods(["POST"])
def api_user_reset_password(request, user_id):
    user = _shop_user(user_id)
    if not user:
        return _err("Account not found", 404)
    temp = secrets.token_urlsafe(9)          # shown ONCE, never stored in plain text
    user.set_password(temp)
    user.save()
    membership = user.shop_memberships.first()
    audit(request, membership.shop if membership else None,
          "password_reset_by_admin", user.username)
    return JsonResponse({"username": user.username, "temporary_password": temp})


@superuser_only(api=True)
@require_http_methods(["PATCH"])
def api_user_item(request, user_id):
    user = _shop_user(user_id)
    if not user:
        return _err("Account not found", 404)
    data = _json(request)
    if data is None or "active" not in data:
        return _err("Invalid request")
    user.is_active = bool(data["active"])
    user.save(update_fields=["is_active"])
    membership = user.shop_memberships.first()
    audit(request, membership.shop if membership else None,
          "account_active_changed", f"{user.username} active={user.is_active}")
    return JsonResponse({"ok": True, "active": user.is_active})


# ----------------------------------------------------------------
# reports across shops
# ----------------------------------------------------------------

def _all_shops_report(request):
    start, end = parse_range(
        request.GET.get("range", "today"),
        request.GET.get("start"),
        request.GET.get("end"),
    )
    rows = []
    for shop in Shop.objects.all().order_by("name"):
        r = build_report(shop, start, end, daily_rows=False)
        rows.append({
            "shop_id": shop.id,
            "shop": shop.name,
            "active": shop.is_active,
            "sales": r["sales"]["collected"],
            "cash": r["sales"]["cash"],
            "upi_verified": r["sales"]["upi_verified"],
            "upi_owner_confirmed": r["sales"]["upi_owner_confirmed"],
            "orders": r["orders"]["count"],
            "cancelled": r["orders"]["cancelled"],
            "expenses": r["expenses"]["total"],
            "estimated_profit": r["estimated_profit"],
            "best_item": r["best_selling"][0]["name"] if r["best_selling"] else "",
        })
    rows.sort(key=lambda x: (-x["sales"], x["shop"]))
    for i, row in enumerate(rows, 1):
        row["rank"] = i
    totals = {k: sum(r[k] for r in rows) for k in
              ("sales", "cash", "upi_verified", "upi_owner_confirmed", "orders", "cancelled", "expenses", "estimated_profit")}
    return start, end, rows, totals


@superuser_only(api=True)
def api_reports(request):
    try:
        start, end, rows, totals = _all_shops_report(request)
    except RangeError as exc:
        return _err(str(exc))
    return JsonResponse({
        "start": start.isoformat(), "end": end.isoformat(),
        "shops": rows, "totals": totals,
        "top_shop": rows[0]["shop"] if rows and rows[0]["sales"] > 0 else "",
        "note": "Profit is an estimate: collected sales minus recorded expenses.",
    })


@superuser_only(api=True)
def api_reports_csv(request):
    try:
        start, end, rows, totals = _all_shops_report(request)
    except RangeError as exc:
        return _err(str(exc))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["CHAYAKADA all-shops report", start.isoformat(), end.isoformat()])
    w.writerow(["Rank", "Shop", "Sales", "Cash", "UPI (gateway)", "UPI (owner confirmed)", "Orders",
                "Cancelled", "Expenses", "Estimated profit", "Best item"])
    for r in rows:
        w.writerow([r["rank"], r["shop"], r["sales"], r["cash"], r["upi_verified"], r["upi_owner_confirmed"],
                    r["orders"], r["cancelled"], r["expenses"], r["estimated_profit"], r["best_item"]])
    w.writerow(["", "TOTAL", totals["sales"], totals["cash"], totals["upi_verified"], totals["upi_owner_confirmed"],
                totals["orders"], totals["cancelled"], totals["expenses"], totals["estimated_profit"], ""])
    resp = HttpResponse("\ufeff" + out.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="chayakada-all-shops-{start}_{end}.csv"'
    return resp


# ----------------------------------------------------------------
# audit log
# ----------------------------------------------------------------

@superuser_only(api=True)
def api_audit(request):
    qs = AuditLog.objects.select_related("shop", "user")
    shop_id = request.GET.get("shop")
    if shop_id:
        qs = qs.filter(shop_id=shop_id) if shop_id.isdigit() else qs.none()
    rows = qs[:300]
    return JsonResponse({"logs": [
        {
            "at": timezone.localtime(a.created_at).isoformat(),
            "shop": a.shop.name if a.shop else "",
            "user": a.user.username if a.user else "",
            "action": a.action,
            "detail": a.detail,
        } for a in rows
    ]})


# ----------------------------------------------------------------
# system: health + backup
# ----------------------------------------------------------------

def make_backup():
    """Copy the SQLite database to backups/ (safe even while the site is running)."""
    if not settings.DATABASES["default"]["ENGINE"].endswith("sqlite3"):
        raise RuntimeError("Backup button supports SQLite only. For PostgreSQL use pg_dump.")
    db = Path(str(settings.DATABASES["default"]["NAME"]))
    if not db.is_file():
        raise RuntimeError("Database file not found, nothing to back up.")
    folder = Path(settings.BASE_DIR) / "backups"
    folder.mkdir(exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    target = folder / f"chayakada-{stamp}.sqlite3"
    src = sqlite3.connect(str(db))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


@superuser_only(api=True)
def api_system(request):
    db_ok = True
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
    except Exception:
        db_ok = False

    db_path = Path(settings.DATABASES["default"]["NAME"])
    folder = Path(settings.BASE_DIR) / "backups"
    backups = sorted(folder.glob("chayakada-*.sqlite3"), reverse=True)[:10] if folder.exists() else []

    return JsonResponse({
        "database_ok": db_ok,
        "database_engine": settings.DATABASES["default"]["ENGINE"].split(".")[-1],
        "database_mb": round(db_path.stat().st_size / 1_048_576, 2) if db_path.exists() else None,
        "python": sys.version.split()[0],
        "django": django.get_version(),
        "debug_mode": settings.DEBUG,
        "secure_cookies": bool(getattr(settings, "SESSION_COOKIE_SECURE", False)),
        "site_url": settings.SITE_URL,
        "shops_with_online_payment": sum(1 for s in Shop.objects.all() if s.razorpay_key_id and s.razorpay_key_secret_enc),
        "django_admin_path": "/" + settings.ADMIN_URL,
        "counts": {
            "shops": Shop.objects.count(), "orders": Order.objects.count(),
            "bills": Bill.objects.count(), "users": User.objects.count(),
        },
        "backups": [{"name": b.name, "mb": round(b.stat().st_size / 1_048_576, 2)} for b in backups],
        "warnings": [w for w in (
            "DEBUG is ON. Turn it off (DEBUG=0 in .env) before real customers use the site." if settings.DEBUG else "",
            "SITE_URL is still a local address. QR codes will not work on customers' phones." if "127.0.0.1" in settings.SITE_URL or "localhost" in settings.SITE_URL else "",
        ) if w],
    })


@superuser_only(api=True)
@require_http_methods(["POST"])
def api_backup(request):
    try:
        target = make_backup()
    except Exception as exc:
        return _err(str(exc), 500)
    audit(request, None, "backup_created", target.name)
    return JsonResponse({"ok": True, "file": target.name})
