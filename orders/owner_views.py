"""Owner panel: dashboard numbers, reports, expenses, tables/QR, settings, staff.

Access rules
------------
* Every view resolves the shop from the logged-in user's ShopMembership.
  A shop id is NEVER taken from the request, so one owner cannot reach
  another shop's data.
* Role "owner" can do everything. Role "staff" can only run orders/billing.
"""
import csv
import io
import json
import re
import zipfile
from datetime import time
from functools import wraps

import segno
from django.conf import settings
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from . import payments as pay
from .assistant import answer as assistant_answer
from .secrets_box import seal
from .audit import audit
from .models import (
    Bill, ChatBan, ChatPresence, ChatReport, Expense, MenuItem, Shop,
    ShopMembership, Table,
)
from .services import (
    RangeError,
    build_report,
    dashboard_summary,
    parse_range,
    recent_stock_movements,
    stock_overview,
)

User = get_user_model()

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,30}$")
ALLOWED_LOGO_TYPES = {"JPEG", "PNG", "WEBP"}
MAX_LOGO_BYTES = 3 * 1024 * 1024


# ----------------------------------------------------------------
# access helpers
# ----------------------------------------------------------------

def _shop_and_role(request):
    from .views import get_owner_shop  # reuse existing shop resolver

    shop = get_owner_shop(request)
    if not shop:
        return None, None
    membership = ShopMembership.objects.filter(
        user=request.user, shop=shop
    ).first()
    return shop, (membership.role if membership else None)


def panel(api=False, owner_only=True):
    """Decorator. Passes (request, shop, role, ...) to the view."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if api:
                    return JsonResponse({"error": "Login required"}, status=401)
                return redirect("/login/")

            shop, role = _shop_and_role(request)

            if not shop:
                if api:
                    return JsonResponse({"error": "Shop access denied"}, status=403)
                return HttpResponse("No shop access", status=403)

            if owner_only and role != ShopMembership.Role.OWNER:
                if api:
                    return JsonResponse({"error": "Owner access only"}, status=403)
                return HttpResponse("Owner access only", status=403)

            return view(request, shop, role, *args, **kwargs)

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


# ----------------------------------------------------------------
# pages
# ----------------------------------------------------------------

def _page(template):
    @panel(api=False, owner_only=True)
    @ensure_csrf_cookie
    def view(request, shop, role):
        return render(request, template, {"shop": shop, "role": role})
    return view


reports_page = _page("orders/owner_reports.html")
expenses_page = _page("orders/owner_expenses.html")
tables_page = _page("orders/owner_tables.html")
settings_page = _page("orders/owner_settings.html")


# ----------------------------------------------------------------
# dashboard
# ----------------------------------------------------------------

@panel(api=True, owner_only=False)
def api_summary(request, shop, role):
    data = dashboard_summary(shop)
    data["shop"] = {
        "name": shop.name,
        "is_open": shop.is_open,
        "logo": shop.logo.url if shop.logo else "",
    }
    if role != ShopMembership.Role.OWNER:
        # staff do not see money figures
        for key in ("sales_today", "cash_today", "upi_today", "expenses_today"):
            data.pop(key, None)
    return JsonResponse(data)


# ----------------------------------------------------------------
# reports
# ----------------------------------------------------------------

def _report_from_request(request, shop):
    start, end = parse_range(
        request.GET.get("range", "today"),
        request.GET.get("start"),
        request.GET.get("end"),
    )
    return build_report(shop, start, end)


@panel(api=True)
def api_report(request, shop, role):
    try:
        report = _report_from_request(request, shop)
    except RangeError as exc:
        return _err(str(exc))
    report["stock"] = stock_overview(shop)
    report["stock_movements"] = recent_stock_movements(shop)
    return JsonResponse(report)


@panel(api=True)
def api_report_csv(request, shop, role):
    try:
        report = _report_from_request(request, shop)
    except RangeError as exc:
        return _err(str(exc))

    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["CHAYAKADA report", shop.name])
    w.writerow(["From", report["start"], "To", report["end"]])
    w.writerow([])
    w.writerow(["Collected sales", report["sales"]["collected"]])
    w.writerow(["Cash", report["sales"]["cash"]])
    w.writerow(["UPI (verified by gateway)", report["sales"]["upi_verified"]])
    w.writerow(["UPI (confirmed by owner)", report["sales"]["upi_owner_confirmed"]])
    w.writerow(["Paid bills", report["sales"]["paid_bills"]])
    w.writerow(["Orders (not cancelled)", report["orders"]["count"]])
    w.writerow(["Cancelled orders", report["orders"]["cancelled"]])
    w.writerow(["Expenses", report["expenses"]["total"]])
    w.writerow(["Estimated profit (estimate only)", report["estimated_profit"]])
    w.writerow([])
    w.writerow(["Date", "Sales", "Orders", "Expenses"])
    for d in report["daily"]:
        w.writerow([d["date"], d["sales"], d["orders"], d["expenses"]])
    w.writerow([])
    w.writerow(["Item", "Qty sold", "Revenue"])
    for i in report["best_selling"]:
        w.writerow([i["name"], i["qty"], i["revenue"]])
    w.writerow([])
    w.writerow(["Expense category", "Amount"])
    for cat, amt in report["expenses"]["by_category"].items():
        w.writerow([cat, amt])

    # BOM so Excel on Windows shows Malayalam correctly
    resp = HttpResponse(
        "\ufeff" + out.getvalue(), content_type="text/csv; charset=utf-8"
    )
    resp["Content-Disposition"] = (
        f'attachment; filename="chayakada-report-{report["start"]}_{report["end"]}.csv"'
    )
    return resp


# ----------------------------------------------------------------
# expenses
# ----------------------------------------------------------------

def _expense_dict(e):
    return {
        "id": e.id,
        "category": e.category,
        "category_label": e.get_category_display(),
        "amount": e.amount,
        "description": e.description,
        "date": e.date.isoformat(),
    }


def _clean_expense(data):
    from datetime import date as _date

    category = data.get("category")
    if category not in Expense.Category.values:
        raise ValueError("Choose a valid category")
    try:
        amount = int(data.get("amount"))
    except (TypeError, ValueError):
        raise ValueError("Enter a valid amount")
    if not 1 <= amount <= 10_000_000:
        raise ValueError("Amount must be between 1 and 10,000,000")
    try:
        day = _date.fromisoformat(str(data.get("date", "")))
    except ValueError:
        raise ValueError("Choose a valid date")
    if day > timezone.localdate():
        raise ValueError("Expense date cannot be in the future")
    return {
        "category": category,
        "amount": amount,
        "date": day,
        "description": str(data.get("description", "")).strip()[:200],
    }


@panel(api=True)
@require_http_methods(["GET", "POST"])
def api_expenses(request, shop, role):

    if request.method == "GET":
        qs = Expense.objects.filter(shop=shop)
        try:
            if request.GET.get("range"):
                start, end = parse_range(
                    request.GET["range"],
                    request.GET.get("start"),
                    request.GET.get("end"),
                )
                qs = qs.filter(date__gte=start, date__lte=end)
        except RangeError as exc:
            return _err(str(exc))
        rows = list(qs[:500])
        return JsonResponse({
            "expenses": [_expense_dict(e) for e in rows],
            "total": sum(e.amount for e in rows),
            "categories": [{"value": v, "label": l} for v, l in Expense.Category.choices],
        })

    data = _json(request)
    if data is None:
        return _err("Invalid JSON")
    try:
        clean = _clean_expense(data)
    except ValueError as exc:
        return _err(str(exc))

    expense = Expense.objects.create(shop=shop, created_by=request.user, **clean)
    audit(request, shop, "expense_added",
          f"{expense.category} Rs {expense.amount} on {expense.date}")
    return JsonResponse(_expense_dict(expense), status=201)


@panel(api=True)
@require_http_methods(["PATCH", "DELETE"])
def api_expense_item(request, shop, role, expense_id):

    expense = Expense.objects.filter(id=expense_id, shop=shop).first()
    if not expense:
        return _err("Expense not found", 404)

    if request.method == "DELETE":
        audit(request, shop, "expense_deleted",
              f"{expense.category} Rs {expense.amount} on {expense.date}")
        expense.delete()
        return JsonResponse({"ok": True})

    data = _json(request)
    if data is None:
        return _err("Invalid JSON")
    merged = {**_expense_dict(expense), **data}
    try:
        clean = _clean_expense(merged)
    except ValueError as exc:
        return _err(str(exc))
    for key, value in clean.items():
        setattr(expense, key, value)
    expense.save()
    audit(request, shop, "expense_edited", f"#{expense.id} Rs {expense.amount}")
    return JsonResponse(_expense_dict(expense))


# ----------------------------------------------------------------
# tables & QR
# ----------------------------------------------------------------

def _table_url(shop, table):
    return (
        f"{settings.SITE_URL.rstrip('/')}/chaya.html"
        f"?shop={shop.slug}&table={table.number}"
    )


def _qr_png(shop, table):
    buffer = io.BytesIO()
    segno.make(_table_url(shop, table), error="m").save(
        buffer, kind="png", scale=12, border=4
    )
    return buffer.getvalue()


def _table_dict(shop, t):
    open_bill = Bill.objects.filter(
        shop=shop, table=t, paid_at__isnull=True
    ).first()
    return {
        "id": t.id,
        "number": t.number,
        "active": t.is_active,
        "status": "occupied" if open_bill else "free",
        "open_bill_total": open_bill.total if open_bill else 0,
        "url": _table_url(shop, t),
    }


@panel(api=True)
@require_http_methods(["GET", "POST"])
def api_tables(request, shop, role):

    if request.method == "GET":
        tables = Table.objects.filter(shop=shop).order_by("number")
        return JsonResponse({"tables": [_table_dict(shop, t) for t in tables]})

    data = _json(request)
    if data is None:
        return _err("Invalid JSON")
    try:
        number = int(data.get("number"))
    except (TypeError, ValueError):
        return _err("Enter a table number")
    if not 1 <= number <= 999:
        return _err("Table number must be between 1 and 999")

    try:
        with transaction.atomic():
            table = Table.objects.create(shop=shop, number=number)
    except IntegrityError:
        return _err(f"Table {number} already exists")

    audit(request, shop, "table_added", f"Table {number}")
    return JsonResponse(_table_dict(shop, table), status=201)


@panel(api=True)
@require_http_methods(["PATCH", "DELETE"])
def api_table_item(request, shop, role, table_id):

    table = Table.objects.filter(id=table_id, shop=shop).first()
    if not table:
        return _err("Table not found", 404)

    has_open = Bill.objects.filter(
        shop=shop, table=table, paid_at__isnull=True
    ).exists()

    if request.method == "DELETE":
        if has_open:
            return _err("This table has an unpaid bill. Close the bill first.", 409)
        number = table.number
        if Bill.objects.filter(table=table).exists():
            # history must be kept -> switch off instead of deleting
            table.is_active = False
            table.save(update_fields=["is_active"])
            audit(request, shop, "table_deactivated", f"Table {number}")
            return JsonResponse({"ok": True, "deactivated": True})
        table.delete()
        audit(request, shop, "table_deleted", f"Table {number}")
        return JsonResponse({"ok": True, "deactivated": False})

    data = _json(request)
    if data is None:
        return _err("Invalid JSON")

    if "active" in data:
        table.is_active = bool(data["active"])

    if "number" in data:
        if has_open:
            return _err("Cannot renumber a table with an unpaid bill.", 409)
        try:
            number = int(data["number"])
        except (TypeError, ValueError):
            return _err("Enter a table number")
        if not 1 <= number <= 999:
            return _err("Table number must be between 1 and 999")
        table.number = number

    try:
        with transaction.atomic():
            table.save()
    except IntegrityError:
        return _err("That table number already exists")

    audit(request, shop, "table_edited", f"Table {table.number}")
    return JsonResponse(_table_dict(shop, table))


@panel(api=True, owner_only=False)
def qr_png(request, shop, role, table_id):
    table = Table.objects.filter(id=table_id, shop=shop).first()
    if not table:
        return _err("Table not found", 404)
    resp = HttpResponse(_qr_png(shop, table), content_type="image/png")
    resp["Content-Disposition"] = (
        f'attachment; filename="{shop.slug}-table-{table.number}.png"'
    )
    return resp


@panel(api=True, owner_only=False)
def qr_zip(request, shop, role):
    tables = Table.objects.filter(shop=shop, is_active=True).order_by("number")
    if not tables:
        return _err("Add tables first", 404)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for t in tables:
            z.writestr(f"{shop.slug}-table-{t.number}.png", _qr_png(shop, t))
    resp = HttpResponse(buffer.getvalue(), content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="{shop.slug}-qr-codes.zip"'
    return resp


# ----------------------------------------------------------------
# settings: profile, logo, password, staff
# ----------------------------------------------------------------

def _parse_time(value):
    if value in (None, ""):
        return None
    try:
        hh, mm = str(value).split(":")[:2]
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        raise ValueError("Time must look like 09:30")


def _settings_dict(shop):
    return {
        "name": shop.name,
        "address": shop.address,
        "phone": shop.phone,
        "opens_at": shop.opens_at.strftime("%H:%M") if shop.opens_at else "",
        "closes_at": shop.closes_at.strftime("%H:%M") if shop.closes_at else "",
        "is_open": shop.is_open,
        "notification_sound": shop.notification_sound,
        "milk_ml_per_tea": shop.milk_ml_per_tea if shop.milk_ml_per_tea is not None else "",
        "chat_enabled": shop.chat_enabled,
        "chat_images_enabled": shop.chat_images_enabled,
        # payment secrets are NEVER sent back; only whether they are saved
        "razorpay_key_id": shop.razorpay_key_id,
        "razorpay_configured": pay.shop_keys(shop) is not None,
        "razorpay_mode": ("live" if shop.razorpay_key_id.startswith("rzp_live_") else "test") if shop.razorpay_key_id else "",
        "webhook_configured": bool(shop.razorpay_webhook_secret_enc),
        "webhook_url": f"{settings.SITE_URL.rstrip('/')}/api/pay/webhook/{shop.slug}/",
        "upi_id": shop.upi_id,
        "logo": shop.logo.url if shop.logo else "",
    }


def _check_logo(upload):
    from PIL import Image

    if upload.size > MAX_LOGO_BYTES:
        raise ValueError("Logo must be smaller than 3 MB")
    try:
        img = Image.open(upload)
        fmt = img.format
        img.verify()
    except Exception:
        raise ValueError("That file is not a valid image")
    if fmt not in ALLOWED_LOGO_TYPES:
        raise ValueError("Logo must be JPEG, PNG or WEBP")
    upload.seek(0)
    ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[fmt]
    upload.name = f"logo.{ext}"  # never trust the uploaded file name


@panel(api=True)
@require_http_methods(["GET", "POST"])
def api_settings(request, shop, role):

    if request.method == "GET":
        return JsonResponse(_settings_dict(shop))

    # multipart form (logo upload) or JSON
    if request.content_type and request.content_type.startswith("multipart"):
        source = request.POST
    else:
        source = _json(request)
        if source is None:
            return _err("Invalid JSON")

    name = str(source.get("name", shop.name)).strip()
    if not name or len(name) > 150:
        return _err("Shop name is required (max 150 characters)")

    try:
        opens = _parse_time(source.get("opens_at", ""))
        closes = _parse_time(source.get("closes_at", ""))
    except ValueError as exc:
        return _err(str(exc))

    def as_bool(v, default):
        if v is None:
            return default
        return str(v).lower() in ("1", "true", "on", "yes")

    shop.name = name
    shop.address = str(source.get("address", shop.address)).strip()[:400]
    shop.phone = str(source.get("phone", shop.phone)).strip()[:20]
    shop.opens_at = opens
    shop.closes_at = closes
    shop.is_open = as_bool(source.get("is_open"), shop.is_open)
    shop.notification_sound = as_bool(
        source.get("notification_sound"), shop.notification_sound
    )

    shop.chat_enabled = as_bool(source.get("chat_enabled"), shop.chat_enabled)
    # photos only make sense when chat itself is on
    shop.chat_images_enabled = (
        as_bool(source.get("chat_images_enabled"), shop.chat_images_enabled)
        and shop.chat_enabled
    )

    if "milk_ml_per_tea" in source:
        raw_milk = str(source.get("milk_ml_per_tea", "")).strip()
        if raw_milk == "":
            shop.milk_ml_per_tea = None
        else:
            try:
                milk = int(raw_milk)
            except ValueError:
                return _err("Milk per tea must be a number (ml)")
            if not 1 <= milk <= 1000:
                return _err("Milk per tea must be between 1 and 1000 ml")
            shop.milk_ml_per_tea = milk

    # ---- online payment settings (the owner's own Razorpay account / UPI ID) ----
    if str(source.get("clear_razorpay", "")).lower() in ("1", "true", "on", "yes"):
        shop.razorpay_key_id = ""
        shop.razorpay_key_secret_enc = ""
        shop.razorpay_webhook_secret_enc = ""
        audit(request, shop, "razorpay_keys_removed", "")
    else:
        new_id = str(source.get("razorpay_key_id", "")).strip()
        new_secret = str(source.get("razorpay_key_secret", "")).strip()
        new_hook = str(source.get("razorpay_webhook_secret", "")).strip()
        if new_id:
            if not re.fullmatch(r"rzp_(test|live)_[A-Za-z0-9]{6,40}", new_id):
                return _err("Razorpay Key ID looks like rzp_test_xxxxx or rzp_live_xxxxx")
            shop.razorpay_key_id = new_id
        if new_secret:
            if not 10 <= len(new_secret) <= 80:
                return _err("Razorpay Key Secret length looks wrong")
            shop.razorpay_key_secret_enc = seal(new_secret)
        if new_hook:
            if not 6 <= len(new_hook) <= 80:
                return _err("Webhook secret must be 6 to 80 characters")
            shop.razorpay_webhook_secret_enc = seal(new_hook)
        if new_id or new_secret or new_hook:
            audit(request, shop, "razorpay_keys_changed", "secrets not logged")

    if "upi_id" in source:
        upi = str(source.get("upi_id", "")).strip()
        if upi and not pay.UPI_ID_RE.match(upi):
            return _err("UPI ID looks like name@bank")
        shop.upi_id = upi

    logo = request.FILES.get("logo")
    if logo:
        try:
            _check_logo(logo)
        except ValueError as exc:
            return _err(str(exc))
        shop.logo = logo

    shop.save()
    audit(request, shop, "settings_changed", f"is_open={shop.is_open}")
    return JsonResponse(_settings_dict(shop))


@panel(api=True, owner_only=False)
@require_http_methods(["POST"])
def api_password(request, shop, role):
    data = _json(request)
    if data is None:
        return _err("Invalid JSON")

    if not request.user.check_password(str(data.get("current", ""))):
        return _err("Current password is wrong")

    new = str(data.get("new", ""))
    try:
        validate_password(new, request.user)
    except ValidationError as exc:
        return _err(" ".join(exc.messages))

    request.user.set_password(new)
    request.user.save()
    update_session_auth_hash(request, request.user)  # stay logged in
    audit(request, shop, "password_changed", request.user.username)
    return JsonResponse({"ok": True})


@panel(api=True)
@require_http_methods(["GET", "POST"])
def api_staff(request, shop, role):

    if request.method == "GET":
        rows = ShopMembership.objects.filter(shop=shop).select_related("user")
        return JsonResponse({"members": [
            {
                "id": m.id,
                "username": m.user.username,
                "role": m.role,
                "active": m.user.is_active,
                "you": m.user_id == request.user.id,
            } for m in rows
        ]})

    data = _json(request)
    if data is None:
        return _err("Invalid JSON")

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not USERNAME_RE.match(username):
        return _err("Username: 3-30 letters, numbers, . _ - @")
    if User.objects.filter(username__iexact=username).exists():
        return _err("That username is already taken")
    try:
        validate_password(password)
    except ValidationError as exc:
        return _err(" ".join(exc.messages))

    with transaction.atomic():
        user = User.objects.create_user(username=username, password=password)
        membership = ShopMembership.objects.create(
            shop=shop, user=user, role=ShopMembership.Role.STAFF
        )
    audit(request, shop, "staff_created", username)
    return JsonResponse({"id": membership.id, "username": username}, status=201)


@panel(api=True)
@require_http_methods(["DELETE"])
def api_staff_item(request, shop, role, member_id):
    membership = ShopMembership.objects.filter(
        id=member_id, shop=shop
    ).select_related("user").first()
    if not membership:
        return _err("Staff member not found", 404)
    if membership.role == ShopMembership.Role.OWNER:
        return _err("Owner accounts are managed by the Main Admin", 403)

    user = membership.user
    username = user.username
    membership.delete()
    if not user.shop_memberships.exists() and not user.is_superuser:
        user.is_active = False  # keep the row (audit/history), block login
        user.save(update_fields=["is_active"])
    audit(request, shop, "staff_removed", username)
    return JsonResponse({"ok": True})


# ----------------------------------------------------------------
# AI assistant (tea cartoon). Owner only; answers ONLY from this shop's data.
# ----------------------------------------------------------------

@panel(api=True)
@require_http_methods(["POST"])
def api_assistant(request, shop, role):
    data = _json(request)
    if data is None:
        return _err("Invalid JSON")
    message = data.get("message", "")
    if not isinstance(message, str) or len(message) > 300:
        return _err("Message must be text, up to 300 characters")
    return JsonResponse(assistant_answer(shop, message))


# ----------------------------------------------------------------
# Customer chat reports (owner decides what happens)
# ----------------------------------------------------------------

def _report_dict(r):
    return {
        "id": r.id,
        "at": timezone.localtime(r.created).isoformat(),
        "reported_table": r.reported_table,
        "reported_group": r.reported_group,
        "reporter_table": r.reporter_table,
        "reason": r.reason,
        "evidence": r.evidence,
        "had_image": r.had_image,
        "handled": r.handled,
    }


@panel(api=True)
@require_http_methods(["GET"])
def api_chat_reports(request, shop, role):
    rows = ChatReport.objects.filter(shop=shop)[:50]
    return JsonResponse({
        "enabled": shop.chat_enabled,
        "reports": [_report_dict(r) for r in rows],
        "open": ChatReport.objects.filter(shop=shop, handled=False).count(),
    })


@panel(api=True)
@require_http_methods(["POST"])
def api_chat_report_item(request, shop, role, report_id):
    report = ChatReport.objects.filter(id=report_id, shop=shop).first()
    if not report:
        return _err("Report not found", 404)
    data = _json(request)
    if data is None:
        return _err("Invalid JSON")
    action = data.get("action")

    if action == "ban":
        # ban that phone's chat until the end of today (IST), remove it from the chat now
        now = timezone.localtime()
        end_of_day = now.replace(hour=23, minute=59, second=59, microsecond=0)
        ChatBan.objects.create(
            shop=shop, token=report.reported_token, until=end_of_day,
            reason=report.reason[:300],
        )
        ChatPresence.objects.filter(shop=shop, token=report.reported_token).delete()
        audit(request, shop, "chat_ban", f"table {report.reported_table} banned for today")
    elif action != "dismiss":
        return _err("Unknown action")
    else:
        audit(request, shop, "chat_report_dismissed", f"report #{report.id}")

    report.handled = True
    report.save(update_fields=["handled"])
    return JsonResponse({"ok": True})


@panel(api=True)
@require_http_methods(["POST"])
def api_payments_test(request, shop, role):
    """Ask Razorpay if the saved keys work (no money moves)."""
    keys = pay.shop_keys(shop)
    if not keys:
        return _err("Save your Razorpay Key ID and Key Secret first")
    try:
        pay.razorpay_call(keys[0], keys[1], "GET", "/orders?count=1")
    except RuntimeError as exc:
        return _err(str(exc), 502)
    return JsonResponse({"ok": True, "mode": "live" if keys[0].startswith("rzp_live_") else "test",
                         "webhook_configured": bool(keys[2])})
