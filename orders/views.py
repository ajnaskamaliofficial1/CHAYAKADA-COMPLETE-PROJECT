import json
import re
import threading
import urllib.parse
import urllib.request

import segno

from django.conf import settings
from django.contrib.auth import authenticate, login, logout, get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .models import (
    Bill,
    Order,
    Table,
    MenuItem,
    StockEntry,
    Shop,
    ShopMembership,
    Payment,
)
from .audit import audit
from . import throttle


PHONE_RE = re.compile(r"^\+?[0-9 \-]{8,15}$")


def _err(msg, status=400):
    return JsonResponse({"error": msg}, status=status)


# ==========================================================
# SHOP HELPERS
# ==========================================================

def get_customer_shop(request, data=None):

    slug = request.GET.get("shop", "")

    if data:
        slug = data.get("shop", slug)

    if slug:
        return Shop.objects.filter(
            slug=slug,
            is_active=True
        ).first()

    shops = Shop.objects.filter(is_active=True)

    if shops.count() == 1:
        return shops.first()

    return None


def get_owner_shop(request):

    if not request.user.is_authenticated:
        return None

    shop_id = request.session.get("active_shop_id")

    membership = ShopMembership.objects.filter(
        user=request.user,
        shop_id=shop_id,
        shop__is_active=True
    ).select_related("shop").first()

    if membership:
        return membership.shop

    membership = ShopMembership.objects.filter(
        user=request.user,
        shop__is_active=True
    ).select_related("shop").first()

    if membership:
        request.session["active_shop_id"] = membership.shop_id
        return membership.shop

    return None


def owner_access(request):

    if not request.user.is_authenticated:
        return False

    return ShopMembership.objects.filter(
        user=request.user,
        shop__is_active=True
    ).exists()


# ==========================================================
# AUTHENTICATION
# ==========================================================

@require_http_methods(["GET", "POST"])
@ensure_csrf_cookie
def login_view(request):

    if request.user.is_authenticated:

        if request.user.is_superuser:
            return redirect("/main-admin/")

        if owner_access(request):
            return redirect("/owner/")

    error = ""

    if request.method == "POST":

        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        ip = throttle.client_ip(request)
        key_user = f"login:{ip}:{username.lower()[:40]}"
        key_ip = f"loginip:{ip}"

        if throttle.count(key_user) >= 5 or throttle.count(key_ip) >= 30:
            return render(request, "orders/login.html", {
                "error": "Too many wrong attempts. Please wait 15 minutes and try again."
            }, status=429)

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is not None:

            throttle.clear(key_user)
            login(request, user)

            if user.is_superuser:
                return redirect("/main-admin/")

            membership = ShopMembership.objects.filter(
                user=user,
                shop__is_active=True
            ).select_related("shop").first()

            if membership:

                request.session["active_shop_id"] = membership.shop_id

                return redirect("/owner/")

            logout(request)
            error = "You do not have shop access."

        else:
            throttle.hit(key_user, 900)
            throttle.hit(key_ip, 900)
            error = "Invalid username or password."

    return render(
        request,
        "orders/login.html",
        {"error": error}
    )


@login_required
@require_http_methods(["POST"])
def logout_view(request):

    logout(request)

    return redirect("/login/")


# ==========================================================
# DASHBOARD ROUTER
# ==========================================================

@login_required
def dashboard_router(request):

    if request.user.is_superuser:
        return redirect("/main-admin/")

    if owner_access(request):
        return redirect("/owner/")

    return redirect("/login/")


# ==========================================================
# MAIN ADMIN
# ==========================================================


@login_required
@ensure_csrf_cookie
def owner_dashboard(request):

    if request.user.is_superuser:
        return redirect("/main-admin/")

    memberships = ShopMembership.objects.filter(
        user=request.user,
        shop__is_active=True
    ).select_related("shop")

    if not memberships.exists():
        return HttpResponse("No shop access", status=403)

    shop_id = request.session.get("active_shop_id")

    membership = memberships.filter(
        shop_id=shop_id
    ).first()

    if not membership:
        membership = memberships.first()
        request.session["active_shop_id"] = membership.shop_id

    shop = membership.shop

    return render(
        request,
        "orders/owner_dashboard.html",
        {
            "shop": shop,
            "memberships": memberships,
            "role": membership.role,
        }
    )


# ==========================================================
# OWNER ORDERS DASHBOARD
# ==========================================================

@login_required
@ensure_csrf_cookie
def staff_dashboard(request):

    if not owner_access(request):
        return redirect("/login/")

    shop = get_owner_shop(request)

    if not shop:
        return HttpResponse("Shop access denied", status=403)

    return render(
        request,
        "orders/dashboard.html",
        {
            "shop": shop,
        }
    )


# ==========================================================
# TELEGRAM NOTIFICATION
# ==========================================================

def notify(text):

    token = settings.TELEGRAM_BOT_TOKEN
    chat_id = settings.TELEGRAM_CHAT_ID

    if not (token and chat_id):
        return

    def send():

        try:

            data = urllib.parse.urlencode({
                "chat_id": chat_id,
                "text": text
            }).encode()

            urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=data,
                timeout=6
            )

        except Exception:
            pass

    threading.Thread(
        target=send,
        daemon=True
    ).start()


# ==========================================================
# CUSTOMER MENU API
# ==========================================================

@require_http_methods(["GET"])
def menu(request):

    shop = get_customer_shop(request)

    if not shop:
        return _err("Shop not found", 404)

    items = MenuItem.objects.filter(
        shop=shop
    ).order_by("category", "name")

    return JsonResponse({
        "shop": shop.name,
        "shop_name": shop.name,
        "shop_logo": shop.logo.url if shop.logo else "",
        "shop_open": shop.is_open,
        "chat_enabled": shop.chat_enabled,
        "opens_at": shop.opens_at.strftime("%H:%M") if shop.opens_at else "",
        "closes_at": shop.closes_at.strftime("%H:%M") if shop.closes_at else "",
        "menu": [
            {
                "id": item.id,
                "name": item.name,
                "category": item.category,
                "price": item.price,
                "stock": item.stock,
                "available": item.is_available and item.stock > 0,
                "out_of_stock": item.is_out_of_stock,
                "image": item.image.url if item.image else "",
            }
            for item in items
        ]
    })


# ==========================================================
# CUSTOMER: STATUS OF MY ORDERS (this phone's open bill at this table)
# ==========================================================

@require_http_methods(["GET"])
def my_orders(request):

    shop = get_customer_shop(request)
    token = str(request.GET.get("token", ""))[:64]

    if not shop or len(token) < 8:
        return _err("Not found", 404)

    try:
        number = int(request.GET.get("table", ""))
    except ValueError:
        return _err("Not found", 404)

    # the secret token is stored only on this customer's phone,
    # so nobody else can read this bill
    bill = Bill.objects.filter(
        shop=shop,
        table__number=number,
        token=token,
        paid_at__isnull=True
    ).first()

    if not bill:
        return JsonResponse({"orders": [], "bill_total": 0, "paid": False})

    return JsonResponse({
        "bill": bill.code,
        "bill_total": bill.total,
        "orders": [
            {
                "code": o.code,
                "status": o.status,
                "at": o.created.isoformat(),
                "total": o.total,
                "items": [
                    {"name": i.get("name", ""), "qty": i.get("qty", 0)}
                    for i in (o.items or [])
                ],
            }
            for o in bill.orders.all()
        ],
    })


# ==========================================================
# CUSTOMER ORDER CREATION
# ==========================================================

@csrf_exempt
@require_http_methods(["POST"])
def create_order(request):

    try:
        data = json.loads(request.body or b"{}")

    except ValueError:
        return _err("Invalid JSON")

    shop = get_customer_shop(request, data)

    if not shop:
        return _err("Shop not found", 404)

    if not shop.is_open:
        return _err("Shop is closed right now / കട ഇപ്പോൾ അടച്ചിരിക്കുന്നു", 403)

    # Stop bots from flooding orders / draining stock. Limits are generous because
    # a whole shop's customers can share the shop's own wifi address.
    ip = throttle.client_ip(request)
    if (
        throttle.hit(f"ord:{ip}", 600) > 150
        or throttle.hit(f"ordt:{ip}:{shop.id}:{data.get('table')}", 300) > 15
    ):
        return _err("Too many orders. Please wait a few minutes. / കുറച്ച് കഴിഞ്ഞ് ശ്രമിക്കൂ", 429)

    request_id = str(data.get("request_id", ""))[:64]

    if request_id:
        duplicate = Order.objects.filter(
            bill__shop=shop,
            request_id=request_id
        ).select_related("bill").first()

        if duplicate:
            # Same submission repeated (double tap / retry): return the SAME order
            return JsonResponse({
                "order": duplicate.code,
                "bill": duplicate.bill.code,
                "bill_total": duplicate.bill.total,
                "total": duplicate.total,
                "duplicate": True
            }, status=200)

    raw = data.get("items")

    if not isinstance(raw, list) or not raw or len(raw) > 30:
        return _err("Add at least one item")

    name = str(data.get("name", "")).strip()[:80]

    pay = data.get("pay") if data.get("pay") in ("cash", "upi") else ""

    table = None
    token = ""

    if data.get("table") not in (None, ""):

        try:

            table = Table.objects.get(
                shop=shop,
                number=int(data["table"]),
                is_active=True
            )

        except (Table.DoesNotExist, ValueError, TypeError):
            return _err("Unknown table")

        token = str(data.get("token", ""))[:64]

        if len(token) < 8:
            return _err("Bad session")

        label = f"Table {table.number}"

        phone = ""
        address = ""

    else:

        phone = str(data.get("phone", "")).strip()
        address = str(data.get("address", "")).strip()[:400]

        if not name or not address:
            return _err("Name and address are required")

        if not PHONE_RE.match(phone):
            return _err("Enter a valid phone number")

        label = "Delivery"
        pay = "cash"

    try:

        with transaction.atomic():

            lines = []
            total = 0
            quantities = {}

            for item_data in raw:

                try:
                    item_id = int(item_data["id"])
                    qty = int(item_data["qty"])

                except (KeyError, TypeError, ValueError):
                    return _err("Bad item")

                if not 1 <= qty <= 50:
                    return _err("Invalid quantity")

                quantities[item_id] = (
                    quantities.get(item_id, 0) + qty
                )

            locked_items = {}

            for item_id, qty in quantities.items():

                try:

                    item = MenuItem.objects.select_for_update().get(
                        id=item_id,
                        shop=shop
                    )

                except MenuItem.DoesNotExist:
                    return _err("Menu item not found")

                if not item.is_available:
                    return _err(f"{item.name} is unavailable")

                if item.stock < qty:
                    return _err(
                        f"Not enough stock for {item.name}. "
                        f"Available: {item.stock}"
                    )

                locked_items[item_id] = (item, qty)

            for item_id, (item, qty) in locked_items.items():

                item.stock -= qty
                item.total_sold += qty

                item.save(update_fields=[
                    "stock",
                    "total_sold"
                ])

                StockEntry.objects.create(
                    item=item,
                    entry_type=StockEntry.EntryType.SOLD,
                    quantity=qty
                )

                lines.append({
                    "id": item.id,
                    "name": item.name,
                    "qty": qty,
                    "price": item.price
                })

                total += item.price * qty

            if table:

                bill = Bill.objects.filter(
                    shop=shop,
                    table=table,
                    token=token,
                    paid_at__isnull=True
                ).first()

                if not bill:

                    bill = Bill.objects.create(
                        shop=shop,
                        table=table,
                        token=token,
                        name=name
                    )

                elif name and not bill.name:

                    bill.name = name

                if pay:
                    bill.pay_choice = pay

                bill.save()

            else:

                bill = Bill.objects.create(
                    shop=shop,
                    name=name,
                    phone=phone,
                    address=address
                )

            order = Order.objects.create(
                bill=bill,
                items=lines,
                total=total,
                stock_deducted=True,
                request_id=request_id
            )

            bill_total = bill.total

    except Exception:

        return _err(
            "Order could not be completed. Please try again.",
            500
        )

    notify(
        f"{shop.name}\n"
        f"New order {order.code} - {label}\n"
        + "\n".join(
            f"{item['name']} x {item['qty']}"
            for item in lines
        )
        + f"\nBill so far: Rs {bill_total}"
    )

    return JsonResponse({
        "order": order.code,
        "bill": bill.code,
        "bill_total": bill_total,
        "total": total
    }, status=201)


# ==========================================================
# OWNER BILLS API
# ==========================================================

@login_required
@require_http_methods(["GET"])
def staff_bills(request):

    shop = get_owner_shop(request)

    if not shop:
        return _err("Shop access denied", 403)

    bills = []

    queryset = Bill.objects.filter(
        shop=shop,
        paid_at__isnull=True
    ).select_related("table").prefetch_related("orders", "payments")

    for bill in queryset:

        orders = [
            order for order in bill.orders.all()
            if order.status != "cancelled"
        ]

        if not orders:
            continue

        bills.append({
            "id": bill.id,
            "code": bill.code,
            "table": bill.table.number if bill.table else None,
            "name": bill.name,
            "phone": bill.phone,
            "address": bill.address,
            "pay": bill.pay_choice,
            "total": bill.total,
            "since": orders[0].created.isoformat(),
            # what the customer has done about paying (for the owner to check)
            "claims": [
                {"reference": p.reference, "amount": p.amount,
                 "at": p.created_at.isoformat()}
                for p in bill.payments.all()
                if p.status == "pending" and p.source == "owner"
            ],
            "paid_online": [
                {"amount": p.amount, "at": (p.verified_at or p.created_at).isoformat()}
                for p in bill.payments.all()
                if p.status == "verified" and p.source == "gateway"
            ],

            "orders": [
                {
                    "id": order.id,
                    "code": order.code,
                    "status": order.status,
                    "items": order.items,
                    "at": order.created.isoformat()
                }
                for order in orders
            ]
        })

    bills.sort(
        key=lambda item: (
            item["table"] is None,
            item["table"] or 0,
            item["id"]
        )
    )

    today = {
        "cash": 0,
        "upi": 0,
        "count": 0
    }

    for bill in Bill.objects.filter(
        shop=shop,
        paid_at__date=timezone.localdate()
    ).exclude(method="none"):

        today[bill.method] = (
            today.get(bill.method, 0) + bill.total
        )

        today["count"] += 1

    return JsonResponse({
        "shop": shop.name,
        "bills": bills,
        "today": today
    })


# ==========================================================
# OWNER STOCK API
# ==========================================================

@login_required
@require_http_methods(["GET", "POST"])
def staff_stock(request):

    shop = get_owner_shop(request)

    if not shop:
        return _err("Shop access denied", 403)

    if request.method == "GET":

        items = MenuItem.objects.filter(
            shop=shop
        ).order_by("category", "name")

        return JsonResponse({
            "items": [
                {
                    "id": item.id,
                    "name": item.name,
                    "category": item.category,
                    "price": item.price,
                    "stock": item.stock,
                    "total_added": item.total_added,
                    "total_sold": item.total_sold,
                    "low_stock_threshold": item.low_stock_threshold,
                    "low_stock": item.is_low_stock,
                    "out_of_stock": item.is_out_of_stock,
                    "is_available": item.is_available,
                }
                for item in items
            ]
        })

    try:

        data = json.loads(request.body or b"{}")

        item_id = int(data.get("id"))
        quantity = int(data.get("quantity"))

    except (ValueError, TypeError):
        return _err("Invalid item or quantity")

    if quantity <= 0:
        return _err("Quantity must be greater than zero")

    with transaction.atomic():

        try:

            item = MenuItem.objects.select_for_update().get(
                id=item_id,
                shop=shop
            )

        except MenuItem.DoesNotExist:
            return _err("Item not found", 404)

        item.stock += quantity
        item.total_added += quantity

        item.save(update_fields=[
            "stock",
            "total_added"
        ])

        StockEntry.objects.create(
            item=item,
            entry_type=StockEntry.EntryType.ADDED,
            quantity=quantity
        )

    return JsonResponse({
        "ok": True,
        "item": item.name,
        "stock": item.stock,
        "total_added": item.total_added
    })


# ==========================================================
# OWNER ORDER ACTIONS
# ==========================================================

@login_required
@require_http_methods(["POST"])
def staff_action(request):

    shop = get_owner_shop(request)

    if not shop:
        return _err("Shop access denied", 403)

    try:
        data = json.loads(request.body or b"{}")

    except ValueError:
        return _err("Invalid JSON")

    if data.get("action") == "order":

        status = data.get("status")

        if status not in ("preparing", "served", "cancelled"):
            return _err("Bad status")

        with transaction.atomic():

            try:

                order = Order.objects.select_for_update().get(
                    id=data.get("id"),
                    bill__shop=shop
                )

            except (Order.DoesNotExist, ValueError, TypeError):
                return _err("Order not found", 404)

            if order.status == "cancelled":
                return _err("Cancelled order cannot be changed")

            if status == "cancelled" and order.stock_deducted:

                for line in order.items:

                    item_id = line.get("id")
                    qty = int(line.get("qty", 0))

                    if item_id and qty > 0:

                        item = MenuItem.objects.select_for_update().filter(
                            id=item_id,
                            shop=shop
                        ).first()

                        if item:

                            item.stock += qty
                            item.total_sold = max(
                                0,
                                item.total_sold - qty
                            )

                            item.save(update_fields=[
                                "stock",
                                "total_sold"
                            ])

                            StockEntry.objects.create(
                                item=item,
                                entry_type=StockEntry.EntryType.RETURNED,
                                quantity=qty
                            )

                order.stock_deducted = False

            old_status = order.status
            order.status = status
            order.status_changed_at = timezone.now()

            order.save(update_fields=[
                "status",
                "stock_deducted",
                "status_changed_at"
            ])

            audit(request, shop, "order_status",
                  f"{order.code}: {old_status} -> {status}")

    elif data.get("action") == "pay" and data.get("method") in (
        "cash",
        "upi",
        "upi_owner",
        "none"
    ):

        method = data["method"]

        with transaction.atomic():

            bill = Bill.objects.select_for_update().filter(
                id=data.get("id"),
                shop=shop
            ).first()

            if not bill:
                return _err("Bill not found", 404)

            if bill.paid_at:
                return _err("This bill is already closed", 409)

            if method == "upi_owner":
                # The owner looked at THEIR OWN UPI app and saw the money.
                # Recorded as owner-confirmed (reported separately from gateway-verified UPI).
                bill.payments.filter(source="owner", status="pending").delete()
                Payment.objects.create(
                    shop=shop, bill=bill, method="upi", source="owner",
                    status="verified", amount=bill.total,
                    recorded_by=request.user, verified_at=timezone.now()
                )
                bill.close("upi")

            elif method == "upi":
                # Gateway-verified UPI only. NEVER confirmed by a click. Only a gateway-verified
                # Payment (written by the signed webhook) can close a bill by UPI.
                verified = bill.payments.filter(
                    method="upi", status="verified", source="gateway"
                ).first()

                if not verified:
                    return _err(
                        "UPI payment is not verified by the payment gateway yet. "
                        "Ask the customer to pay again, or take cash.",
                        409
                    )

                bill.close("upi")

            elif method == "cash":

                Payment.objects.create(
                    shop=shop,
                    bill=bill,
                    method="cash",
                    status="verified",
                    amount=bill.total,
                    recorded_by=request.user,
                    verified_at=timezone.now()
                )

                bill.close("cash")

            else:
                # closing a bill with no payment (e.g. cancelled / free)
                bill.close("none")

            audit(request, shop, "bill_closed",
                  f"{bill.code} via {method}, Rs {bill.total}")

    else:

        return _err("Bad action")

    return JsonResponse({"ok": True})


# ==========================================================
# OWNER QR SHEET
# ==========================================================

@login_required
@ensure_csrf_cookie
def qr_sheet(request):

    if not owner_access(request):
        return redirect("/login/")

    shop = get_owner_shop(request)

    if not shop:
        return HttpResponse("Shop access denied", status=403)

    cards = ""

    tables = Table.objects.filter(
        shop=shop,
        is_active=True
    ).order_by("number")

    for table in tables:

        # Customer frontend page
        url = (
            f"{settings.SITE_URL.rstrip('/')}/chaya.html"
            f"?shop={shop.slug}&table={table.number}"
        )

        svg = segno.make(
            url,
            error="m"
        ).svg_inline(
            scale=5,
            dark="#000",
            light="#fff"
        )

        cards += (
            f"<div class='c'>"
            f"<h2>{shop.name}</h2>"
            f"<h3>Table {table.number}</h3>"
            f"{svg}"
            f"<p>Scan to order</p>"
            f"</div>"
        )

    return HttpResponse(
        "<!doctype html>"
        "<meta charset=utf-8>"
        "<title>Table QR codes</title>"
        "<style>"
        "body{font-family:sans-serif;display:flex;"
        "flex-wrap:wrap;gap:16px;padding:16px}"
        ".c{border:2px dashed #999;padding:12px;"
        "text-align:center;width:230px;page-break-inside:avoid}"
        ".c svg{width:190px;height:190px}"
        "</style>"
        + (
            cards
            or "<p>Add tables first.</p>"
        )
    )