import json

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods
from django.db import transaction

from .models import MenuItem, ShopMembership, StockEntry
from .views import get_owner_shop


def owner_membership(request):
    shop = get_owner_shop(request)

    if not shop:
        return None

    return ShopMembership.objects.filter(
        shop=shop,
        user=request.user,
        role="owner"
    ).first()


def menu_error(message, status=400):
    return JsonResponse({
        "success": False,
        "message": message
    }, status=status)


def read_json(request):
    try:
        return json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}


@login_required(login_url="/login/")
@ensure_csrf_cookie
def owner_menu_page(request):
    membership = owner_membership(request)

    if not membership:
        return menu_error("Owner access required", 403)

    return render(
        request,
        "orders/menu_management.html",
        {"shop": membership.shop}
    )


@login_required(login_url="/login/")
@require_http_methods(["GET", "POST"])
def owner_menu_api(request):

    membership = owner_membership(request)

    if not membership:
        return menu_error("Owner access required", 403)

    shop = membership.shop

    if request.method == "GET":

        items = MenuItem.objects.filter(
            shop=shop
        ).order_by("category", "name")

        data = []

        for item in items:
            data.append({
                "id": item.id,
                "name": item.name,
                "category": item.category,
                "price": item.price,
                "stock": item.stock,
                "total_added": item.total_added,
                "total_sold": item.total_sold,
                "low_stock_threshold": item.low_stock_threshold,
                "is_available": item.is_available,
                "out_of_stock": item.is_out_of_stock,
                "image": (
                    request.build_absolute_uri(item.image.url)
                    if item.image else ""
                )
            })

        return JsonResponse({
            "success": True,
            "shop": shop.name,
            "items": data
        })

    if request.content_type == "application/json":
        data = read_json(request)
    else:
        data = request.POST

    name = str(data.get("name", "")).strip()
    category = str(data.get("category", "")).strip()

    try:
        price = int(data.get("price", 0))
        stock = int(data.get("stock", 0))
    except (TypeError, ValueError):
        return menu_error("Price and stock must be valid numbers")

    if not name:
        return menu_error("Item name is required")

    if not category:
        return menu_error("Category is required")

    if price <= 0:
        return menu_error("Price must be greater than zero")

    if stock < 0:
        return menu_error("Stock cannot be negative")

    if MenuItem.objects.filter(
        shop=shop,
        name__iexact=name
    ).exists():
        return menu_error("An item with this name already exists")

    uploaded_image = request.FILES.get("image")

    if uploaded_image:
        if not uploaded_image.content_type.startswith("image/"):
            return menu_error("Please upload a valid image")

        if uploaded_image.size > 5 * 1024 * 1024:
            return menu_error("Image size must be below 5 MB")

    with transaction.atomic():

        item = MenuItem.objects.create(
            shop=shop,
            name=name,
            category=category,
            price=price,
            stock=stock,
            total_added=stock,
            is_available=True
        )

        if uploaded_image:
            item.image = uploaded_image
            item.save(update_fields=["image"])

        if stock > 0:
            StockEntry.objects.create(
                item=item,
                entry_type="added",
                quantity=stock
            )

    return JsonResponse({
        "success": True,
        "message": "Menu item added successfully",
        "id": item.id
    })


@login_required(login_url="/login/")
@require_http_methods(["POST", "PATCH", "PUT", "DELETE"])
def owner_menu_item_api(request, item_id):

    membership = owner_membership(request)

    if not membership:
        return menu_error("Owner access required", 403)

    shop = membership.shop

    item = MenuItem.objects.filter(
        id=item_id,
        shop=shop
    ).first()

    if not item:
        return menu_error("Menu item not found", 404)

    if request.method == "DELETE":
        item.delete()

        return JsonResponse({
            "success": True,
            "message": "Menu item deleted"
        })

    if request.content_type == "application/json":
        data = read_json(request)
    else:
        data = request.POST

    name = str(data.get("name", item.name)).strip()
    category = str(data.get("category", item.category)).strip()

    try:
        price = int(data.get("price", item.price))
    except (TypeError, ValueError):
        return menu_error("Invalid price")

    if not name or not category:
        return menu_error("Name and category are required")

    if price <= 0:
        return menu_error("Price must be greater than zero")

    duplicate = MenuItem.objects.filter(
        shop=shop,
        name__iexact=name
    ).exclude(id=item.id).exists()

    if duplicate:
        return menu_error("Another item already uses this name")

    uploaded_image = request.FILES.get("image")

    if uploaded_image:
        if not uploaded_image.content_type.startswith("image/"):
            return menu_error("Please upload a valid image")

        if uploaded_image.size > 5 * 1024 * 1024:
            return menu_error("Image size must be below 5 MB")

    item.name = name
    item.category = category
    item.price = price

    if "is_available" in data:
        value = str(data.get("is_available")).lower()
        item.is_available = value in ("true", "1", "yes", "on")

    if uploaded_image:
        item.image = uploaded_image

    item.save()

    return JsonResponse({
        "success": True,
        "message": "Menu item updated successfully"
    })