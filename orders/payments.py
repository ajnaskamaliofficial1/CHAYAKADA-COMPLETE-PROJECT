"""Online payments.

How money flows
---------------
Every shop uses ITS OWN Razorpay account (keys entered by the owner in Settings).
Customer money therefore goes straight to that shop. CHAYAKADA never holds money.

Rules that protect the shop
---------------------------
* The AMOUNT is always calculated here from the bill. The page cannot change it.
* A payment is "verified" only after Razorpay's signature checks out
  (checkout signature or signed webhook). Clicking "I paid" never verifies anything.
* One bill can have at most one verified payment (database rule), and a Razorpay
  payment id can be used only once.
* Amount, currency and status are re-checked on webhooks.
* A "UPI app" payment (customer pays the shop's own UPI ID) is only a CLAIM until the
  owner confirms it; it is reported separately from gateway-verified money.
"""
import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.request

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import throttle
from .audit import audit
from .models import Bill, Payment, Shop
from .secrets_box import unseal

RAZORPAY_API = "https://api.razorpay.com/v1"
UPI_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{2,64}@[A-Za-z]{2,32}$")


# ----------------------------------------------------------------
# gateway helpers (small, separately testable)
# ----------------------------------------------------------------

def shop_keys(shop):
    """(key_id, key_secret, webhook_secret) or None when online payment is not set up."""
    secret = unseal(shop.razorpay_key_secret_enc)
    if shop.razorpay_key_id and secret:
        return shop.razorpay_key_id, secret, unseal(shop.razorpay_webhook_secret_enc)
    return None


def razorpay_call(key_id, key_secret, method, path, payload=None):
    """One call to Razorpay's API. Raises RuntimeError with a plain message on failure."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(RAZORPAY_API + path, data=data, method=method)
    auth = base64.b64encode(f"{key_id}:{key_secret}".encode()).decode()
    req.add_header("Authorization", "Basic " + auth)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise RuntimeError("Razorpay did not accept these keys")
        raise RuntimeError(f"Razorpay error {exc.code}")
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise RuntimeError("Could not reach Razorpay. Try again.")


def create_gateway_order(key_id, key_secret, amount_rupees, receipt, notes):
    """Creates the Razorpay order. Separate function so tests can replace it."""
    return razorpay_call(key_id, key_secret, "POST", "/orders", {
        "amount": int(amount_rupees) * 100,
        "currency": "INR",
        "receipt": receipt[:40],
        "notes": notes,
    })


def verify_checkout_signature(order_id, payment_id, signature, key_secret):
    expected = hmac.new(
        key_secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, str(signature or ""))


def verify_webhook_signature(raw_body, signature, webhook_secret):
    if not webhook_secret:
        return False
    expected = hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature or ""))


# ----------------------------------------------------------------
# request helpers
# ----------------------------------------------------------------

def _err(message, status=400):
    return JsonResponse({"error": message}, status=status)


def _body(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _customer_bill(request, data=None):
    """The customer's own open bill, found by shop + table + secret phone token."""
    src = data if data is not None else request.GET
    shop = Shop.objects.filter(slug=str(src.get("shop", "")), is_active=True).first()
    token = str(src.get("token", ""))[:64]
    if not shop or len(token) < 8:
        return None, None
    try:
        number = int(src.get("table"))
    except (TypeError, ValueError):
        return shop, None
    bill = Bill.objects.filter(
        shop=shop, table__number=number, token=token, paid_at__isnull=True
    ).first()
    return shop, bill


def finalize_gateway_payment(payment, gateway_payment_id):
    """Mark a payment verified (idempotent). Closes the bill when the amount matches.
    Returns "closed", "paid_open" (verified but bill changed) or "already"."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        bill = Bill.objects.select_for_update().get(pk=payment.bill_id)

        if payment.status == "verified":
            return "already"

        # a different payment may already have settled this bill
        if bill.payments.filter(status="verified").exclude(pk=payment.pk).exists():
            payment.status = "failed"
            payment.save(update_fields=["status"])
            return "already"

        payment.status = "verified"
        payment.gateway_payment_id = gateway_payment_id
        payment.verified_at = timezone.now()
        try:
            payment.save(update_fields=["status", "gateway_payment_id", "verified_at"])
        except IntegrityError:
            return "already"

        if bill.paid_at is None and bill.total == payment.amount:
            bill.close("upi")
            return "closed"
        return "paid_open"


# ----------------------------------------------------------------
# customer endpoints
# ----------------------------------------------------------------

@csrf_exempt
@require_http_methods(["GET"])
def pay_options(request):
    shop, bill = _customer_bill(request)
    if not shop:
        return _err("Not found", 404)
    return JsonResponse({
        "online": shop_keys(shop) is not None,
        "upi_id": shop.upi_id,
        "shop_name": shop.name,
        "bill_total": bill.total if bill else 0,
        "bill": bill.code if bill else "",
    })


@csrf_exempt
@require_http_methods(["POST"])
def pay_create(request):
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    shop, bill = _customer_bill(request, data)
    if not shop:
        return _err("Not found", 404)
    keys = shop_keys(shop)
    if not keys:
        return _err("Online payment is not available in this shop", 404)
    if not bill or bill.total <= 0:
        return _err("There is nothing to pay", 409)

    ip = throttle.client_ip(request)
    if throttle.hit(f"pay:{ip}", 600) > 40:
        return _err("Too many tries. Please wait a few minutes.", 429)

    amount = bill.total                              # ALWAYS from the bill, never from the page
    existing = bill.payments.filter(
        method="upi", source="gateway", status="pending", amount=amount
    ).exclude(gateway_order_id="").first()
    if existing:
        return JsonResponse({
            "key_id": keys[0], "order_id": existing.gateway_order_id,
            "amount": amount * 100, "currency": "INR", "name": shop.name,
        })

    try:
        order = create_gateway_order(
            keys[0], keys[1], amount, bill.code,
            {"shop": shop.slug, "table": str(bill.table.number if bill.table else ""), "bill": bill.code},
        )
        order_id = order["id"]
    except (RuntimeError, KeyError) as exc:
        return _err(str(exc) if isinstance(exc, RuntimeError) else "Payment service error", 502)

    Payment.objects.create(
        shop=shop, bill=bill, method="upi", source="gateway", status="pending",
        amount=amount, gateway="razorpay", gateway_order_id=order_id,
    )
    return JsonResponse({
        "key_id": keys[0], "order_id": order_id,
        "amount": amount * 100, "currency": "INR", "name": shop.name,
    })


@csrf_exempt
@require_http_methods(["POST"])
def pay_verify(request):
    """Called by the page after Razorpay Checkout succeeds. Signature decides, not the page."""
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    shop = Shop.objects.filter(slug=str(data.get("shop", "")), is_active=True).first()
    keys = shop_keys(shop) if shop else None
    if not keys:
        return _err("Not found", 404)

    order_id = str(data.get("razorpay_order_id", ""))
    payment_id = str(data.get("razorpay_payment_id", ""))
    signature = str(data.get("razorpay_signature", ""))

    payment = Payment.objects.filter(
        shop=shop, gateway_order_id=order_id, source="gateway"
    ).select_related("bill").first()
    token = str(data.get("token", ""))[:64]
    if not payment or len(token) < 8 or payment.bill.token != token:
        return _err("Payment not found", 404)

    if not verify_checkout_signature(order_id, payment_id, signature, keys[1]):
        return _err("Payment could not be verified", 400)

    result = finalize_gateway_payment(payment, payment_id)
    if result == "closed":
        audit(None, shop, "online_payment", f"{payment.bill.code} Rs {payment.amount}")
    return JsonResponse({"verified": True, "result": result})


@csrf_exempt
@require_http_methods(["POST"])
def pay_claim(request):
    """Customer paid the shop's own UPI ID and tells us. NOT a verification."""
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    shop, bill = _customer_bill(request, data)
    if not shop:
        return _err("Not found", 404)
    if not shop.upi_id:
        return _err("This shop has no UPI ID", 404)
    if not bill or bill.total <= 0:
        return _err("There is nothing to pay", 409)

    ref = re.sub(r"\D", "", str(data.get("reference", "")))
    if len(ref) != 4:
        return _err("Enter the last 4 digits of the UPI reference number")

    ip = throttle.client_ip(request)
    if throttle.hit(f"claim:{ip}", 600) > 20:
        return _err("Too many tries. Please wait a few minutes.", 429)

    bill.payments.filter(source="owner", status="pending").delete()
    Payment.objects.create(
        shop=shop, bill=bill, method="upi", source="owner", status="pending",
        amount=bill.total, reference=ref,
    )
    return JsonResponse({"ok": True})


# ----------------------------------------------------------------
# Razorpay webhook (safety net: works even if the customer closes the page)
# ----------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
def pay_webhook(request, shop_slug):
    shop = Shop.objects.filter(slug=shop_slug).first()
    keys = shop_keys(shop) if shop else None
    if not keys or not keys[2]:
        return _err("Not configured", 404)

    raw = request.body
    if not verify_webhook_signature(raw, request.headers.get("X-Razorpay-Signature", ""), keys[2]):
        return _err("Bad signature", 400)

    try:
        event = json.loads(raw.decode())
        if event.get("event") not in ("payment.captured", "order.paid"):
            return JsonResponse({"ok": True, "ignored": True})
        entity = event["payload"]["payment"]["entity"]
        order_id = entity["order_id"]
        payment_id = entity["id"]
        paid_paise = int(entity["amount"])
        currency = entity.get("currency", "INR")
        status = entity.get("status", "")
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"ok": True, "ignored": True})        # signed but unusable: acknowledge

    payment = Payment.objects.filter(
        shop=shop, gateway_order_id=order_id, source="gateway"
    ).first()
    if not payment:
        return JsonResponse({"ok": True, "ignored": True})
    if currency != "INR" or status != "captured" or paid_paise != payment.amount * 100:
        audit(None, shop, "payment_mismatch", f"order {order_id}: got {paid_paise} paise {status}")
        return JsonResponse({"ok": True, "ignored": True})

    result = finalize_gateway_payment(payment, payment_id)
    if result == "closed":
        audit(None, shop, "online_payment", f"{payment.bill.code} Rs {payment.amount} (webhook)")
    return JsonResponse({"ok": True, "result": result})
