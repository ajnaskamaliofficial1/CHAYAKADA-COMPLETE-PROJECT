from pathlib import Path

from django.contrib import admin
from django.urls import include, path
from django.conf import settings
from django.conf.urls.static import static
from django.http import FileResponse, Http404
from django.shortcuts import redirect

admin.site.site_header = "Chayakada"


def customer_page(request):
    frontend_file = settings.BASE_DIR / "frontend" / "chaya.html"

    if not frontend_file.exists():
        raise Http404("Customer page not found")

    return FileResponse(
        open(frontend_file, "rb"),
        content_type="text/html; charset=utf-8"
    )


def robots(request):
    from django.http import HttpResponse
    return HttpResponse(
        "User-agent: *\nDisallow: /owner/\nDisallow: /staff/\nDisallow: /main-admin/\n"
        "Disallow: /login/\nDisallow: /api/\n",
        content_type="text/plain",
    )


def home(request):
    # Visitors with a table QR (?table=..) go to the ordering page, everyone else to login
    if request.GET.get("table") or request.GET.get("shop"):
        return redirect("/chaya.html?" + request.META.get("QUERY_STRING", ""))
    return redirect("/login/")


urlpatterns = [
    path("", home, name="home"),
    path("robots.txt", robots),
    path(settings.ADMIN_URL, admin.site.urls),
    path("chaya.html", customer_page, name="customer_page"),
    path("", include("orders.urls")),
]

if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )