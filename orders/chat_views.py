"""Customer table-to-table chat.

Safety rules enforced HERE on the server (the page cannot bypass them):
 1. The owner must switch chat on for the shop (default OFF). Photos are a
    second switch (default OFF).
 2. Customers are known only by table number + group (friends/single/family).
 3. FAMILY tables can only see and chat with other FAMILY tables.
    Friends/Single tables can only see and chat with Friends/Single tables.
 4. A chat starts only after the other table ACCEPTS a request.
    Either side can end, block or report at any time.
 5. After a decline or block the same table cannot ask again (30 min / blocked).
 6. Limits: 3 open requests, 20 messages/minute, 500 characters, photos <= 3 MB
    (re-encoded, GPS/EXIF removed, shown blurred until tapped).
 7. Everything is deleted automatically after a few hours.
 8. Reports reach the shop owner, who can ban that phone for the day.
"""
import io
import json
from datetime import timedelta

from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import throttle
from .models import (
    ChatBan, ChatMessage, ChatPresence, ChatReport, ChatThread, Shop, Table,
)

ACTIVE_SECONDS = 90
PEER_GONE_MINUTES = 10
KEEP_HOURS = 6
COOLDOWN_MINUTES = 30
MAX_PENDING_OUT = 3
MAX_MSG_PER_MIN = 20
MAX_TEXT = 500
MAX_IMAGE_BYTES = 3 * 1024 * 1024
GROUPS = [g for g, _ in ChatPresence.Group.choices]


# ----------------------------------------------------------------
# helpers
# ----------------------------------------------------------------

def _err(message, status=400):
    return JsonResponse({"error": message}, status=status)


def _body(request):
    if request.content_type and request.content_type.startswith("multipart"):
        return request.POST
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def compatible(group_a, group_b):
    """Family only with family; friends/single only with friends/single."""
    return (group_a == "family") == (group_b == "family")


def purge_chat_data():
    """Delete old chat data. Called often; cheap."""
    now = timezone.now()
    cutoff = now - timedelta(hours=KEEP_HOURS)
    ChatThread.objects.filter(updated__lt=cutoff).delete()
    ChatPresence.objects.filter(last_seen__lt=cutoff).delete()
    ChatReport.objects.filter(created__lt=now - timedelta(days=14)).delete()
    ChatBan.objects.filter(until__lt=now).delete()


class Gate:
    """Resolved shop + token + current presence for one request."""

    def __init__(self, shop, token, presence):
        self.shop, self.token, self.presence = shop, token, presence


def _gate(request, data=None, need_presence=True):
    """Returns (Gate, None) or (None, error_response)."""
    src = data if data is not None else request.GET
    slug = str(src.get("shop", "") or request.GET.get("shop", ""))
    shop = Shop.objects.filter(slug=slug, is_active=True).first()
    if not shop:
        return None, _err("Shop not found", 404)
    if not shop.chat_enabled:
        return None, JsonResponse({"enabled": False}, status=403)

    token = request.headers.get("X-Chat-Token", "")[:64]
    if len(token) < 8:
        return None, _err("Missing chat token", 401)

    if ChatBan.objects.filter(shop=shop, token=token, until__gte=timezone.now()).exists():
        return None, _err("Chat is switched off for you today", 403)

    presence = ChatPresence.objects.filter(shop=shop, token=token).select_related("table").first()
    if need_presence and not presence:
        return None, _err("Join the chat first", 409)
    if presence:
        presence.last_seen = timezone.now()
        presence.save(update_fields=["last_seen"])
    return Gate(shop, token, presence), None


def _pair_threads(me):
    return ChatThread.objects.filter(a=me) | ChatThread.objects.filter(b=me)


def _other(thread, me):
    return thread.b if thread.a_id == me.id else thread.a


def _thread_for(gate, thread_id):
    try:
        thread = ChatThread.objects.select_related("a__table", "b__table").get(
            id=int(thread_id), shop=gate.shop
        )
    except (ChatThread.DoesNotExist, TypeError, ValueError):
        return None
    if gate.presence.id not in (thread.a_id, thread.b_id):
        return None                      # not your chat: looks like it does not exist
    return thread


def _alive(presence):
    return presence.last_seen >= timezone.now() - timedelta(seconds=ACTIVE_SECONDS)


def _peer_gone(presence):
    return presence.last_seen < timezone.now() - timedelta(minutes=PEER_GONE_MINUTES)


def _unread(thread, me):
    seen = thread.a_read if thread.a_id == me.id else thread.b_read
    return thread.messages.filter(id__gt=seen).exclude(sender=me).count()


# ----------------------------------------------------------------
# state (also the heartbeat that keeps a table "active")
# ----------------------------------------------------------------

@csrf_exempt
@require_http_methods(["GET"])
def chat_state(request):
    slug = request.GET.get("shop", "")
    shop = Shop.objects.filter(slug=slug, is_active=True).first()
    if not shop:
        return _err("Shop not found", 404)
    if not shop.chat_enabled:
        return JsonResponse({"enabled": False})

    gate, error = _gate(request, need_presence=False)
    if error:
        return error
    purge_chat_data()

    base = {"enabled": True, "images": shop.chat_images_enabled}
    me = gate.presence
    if not me:
        return JsonResponse({**base, "me": None})

    now = timezone.now()
    threads = list(
        _pair_threads(me).select_related("a__table", "b__table", "a", "b")
    )

    # chats with someone who left are closed automatically
    for t in threads:
        if t.status == "accepted" and _peer_gone(_other(t, me)):
            t.status = "ended"
            t.save(update_fields=["status"])

    blocked_peers = {
        _other(t, me).id for t in threads if t.status == "blocked"
    }
    latest = {}
    for t in threads:                      # threads are ordered newest first
        latest.setdefault(_other(t, me).id, t)

    peers = (
        ChatPresence.objects.filter(
            shop=gate.shop, visible=True,
            last_seen__gte=now - timedelta(seconds=ACTIVE_SECONDS),
            table__is_active=True,
        )
        .exclude(id=me.id)
        .exclude(table=me.table)
        .exclude(id__in=blocked_peers)
        .select_related("table")
    )
    cooldown_from = now - timedelta(minutes=COOLDOWN_MINUTES)
    tables = []
    for p in peers:
        if not compatible(me.group, p.group):
            continue                       # family never sees non-family, and vice versa
        t = latest.get(p.id)
        relation, thread_id = "none", None
        if t:
            if t.status == "accepted":
                relation, thread_id = "chat", t.id
            elif t.status == "pending":
                relation = "pending_out" if t.a_id == me.id else "pending_in"
                thread_id = t.id
            elif t.status == "declined" and t.a_id == me.id and t.updated >= cooldown_from:
                relation = "cooldown"
        tables.append({
            "peer": p.id, "table": p.table.number, "group": p.group,
            "relation": relation, "thread": thread_id,
        })
    tables.sort(key=lambda x: x["table"])

    incoming, chats = [], []
    for t in threads:
        other = _other(t, me)
        if t.status == "pending" and t.b_id == me.id and _alive(other):
            incoming.append({"thread": t.id, "peer": other.id,
                             "table": other.table.number, "group": other.group})
        elif t.status == "accepted":
            chats.append({"thread": t.id, "peer": other.id, "table": other.table.number,
                          "group": other.group, "unread": _unread(t, me)})

    return JsonResponse({
        **base,
        "me": {"table": me.table.number, "group": me.group, "visible": me.visible},
        "tables": tables, "incoming": incoming, "chats": chats,
    })


# ----------------------------------------------------------------
# join / leave
# ----------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
def chat_join(request):
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    gate, error = _gate(request, data, need_presence=False)
    if error:
        return error

    group = str(data.get("group", ""))
    if group not in GROUPS:
        return _err("Choose Friends, Single or Family")
    try:
        number = int(data.get("table"))
    except (TypeError, ValueError):
        return _err("Table not found", 404)
    table = Table.objects.filter(shop=gate.shop, number=number, is_active=True).first()
    if not table:
        return _err("Table not found", 404)
    visible = str(data.get("visible", "true")).lower() not in ("false", "0", "no")

    if throttle.hit(f"chatjoin:{throttle.client_ip(request)}", 600) > 60:
        return _err("Too many tries. Please wait a few minutes.", 429)

    purge_chat_data()
    presence = gate.presence
    if presence is None:
        presence = ChatPresence.objects.create(
            shop=gate.shop, table=table, token=gate.token, group=group, visible=visible
        )
    else:
        if presence.group != group or presence.table_id != table.id:
            # a changed group could break the family rule: close every open chat
            for t in _pair_threads(presence).filter(status__in=["pending", "accepted"]):
                t.status = "ended"
                t.save(update_fields=["status"])
        presence.group, presence.table, presence.visible = group, table, visible
        presence.last_seen = timezone.now()
        presence.save()
    return JsonResponse({"ok": True, "table": table.number, "group": group, "visible": visible})


@csrf_exempt
@require_http_methods(["POST"])
def chat_leave(request):
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    gate, error = _gate(request, data)
    if error:
        return error
    gate.presence.delete()                 # also removes this person's chats and messages
    return JsonResponse({"ok": True})


# ----------------------------------------------------------------
# requests
# ----------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
def chat_request(request):
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    gate, error = _gate(request, data)
    if error:
        return error
    me = gate.presence

    peer = ChatPresence.objects.filter(
        id=data.get("peer") if str(data.get("peer", "")).isdigit() else 0,
        shop=gate.shop, visible=True,
    ).select_related("table").first()
    if not peer or peer.id == me.id or peer.table_id == me.table_id or not _alive(peer):
        return _err("That table is not available now", 404)
    if not compatible(me.group, peer.group):
        return _err("You cannot chat with that table", 403)

    between = ChatThread.objects.filter(a=me, b=peer) | ChatThread.objects.filter(a=peer, b=me)
    if between.filter(status="blocked").exists():
        return _err("You cannot chat with that table", 403)
    if between.filter(status__in=["pending", "accepted"]).exists():
        return _err("A request or chat already exists", 409)
    recent_decline = between.filter(
        status="declined", a=me,
        updated__gte=timezone.now() - timedelta(minutes=COOLDOWN_MINUTES),
    ).exists()
    if recent_decline:
        return _err("That table said no. Please try again later.", 429)
    if ChatThread.objects.filter(a=me, status="pending").count() >= MAX_PENDING_OUT:
        return _err("You already have 3 waiting requests", 429)

    thread = ChatThread.objects.create(shop=gate.shop, a=me, b=peer)
    return JsonResponse({"ok": True, "thread": thread.id}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
def chat_respond(request):
    """accept / decline / block (for a request), end / block (for an open chat)."""
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    gate, error = _gate(request, data)
    if error:
        return error
    me = gate.presence
    thread = _thread_for(gate, data.get("thread"))
    if not thread:
        return _err("Not found", 404)
    action = str(data.get("action", ""))

    if thread.status == "pending" and thread.b_id == me.id:
        if action == "accept":
            thread.status = "accepted"
        elif action == "decline":
            thread.status = "declined"
        elif action == "block":
            thread.status, thread.blocked_by = "blocked", me
        else:
            return _err("Unknown action")
    elif thread.status == "pending" and thread.a_id == me.id and action == "end":
        thread.status = "ended"                   # cancel my own request
    elif thread.status == "accepted":
        if action == "end":
            thread.status = "ended"
        elif action == "block":
            thread.status, thread.blocked_by = "blocked", me
        else:
            return _err("Unknown action")
    else:
        return _err("Nothing to change", 409)

    thread.updated = timezone.now()
    thread.save()
    return JsonResponse({"ok": True, "status": thread.status})


@csrf_exempt
@require_http_methods(["POST"])
def chat_report(request):
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    gate, error = _gate(request, data)
    if error:
        return error
    me = gate.presence
    thread = _thread_for(gate, data.get("thread"))
    if not thread:
        return _err("Not found", 404)

    other = _other(thread, me)
    last = list(thread.messages.order_by("-id")[:15])[::-1]
    evidence = "\n".join(
        f"Table {m.sender.table.number}: {m.text}" + (" [photo]" if m.image_data else "")
        for m in last
    )
    ChatReport.objects.create(
        shop=gate.shop, thread=thread, reported_token=other.token,
        reported_table=other.table.number, reported_group=other.group,
        reporter_table=me.table.number,
        reason=str(data.get("reason", "")).strip()[:300],
        evidence=evidence[:4000],
        had_image=any(m.image_data for m in last),
    )
    thread.status, thread.blocked_by, thread.updated = "blocked", me, timezone.now()
    thread.save()
    return JsonResponse({"ok": True})


# ----------------------------------------------------------------
# messages
# ----------------------------------------------------------------

def _clean_image(upload):
    """Validate, strip metadata (GPS etc.), shrink. Returns JPEG bytes."""
    from PIL import Image, ImageOps

    if upload.size > MAX_IMAGE_BYTES:
        raise ValueError("Photo must be smaller than 3 MB")
    try:
        img = Image.open(upload)
        fmt = img.format
        img.verify()
        upload.seek(0)
        img = Image.open(upload)
        img = ImageOps.exif_transpose(img)
    except Exception:
        raise ValueError("That file is not a valid photo")
    if fmt not in ("JPEG", "PNG", "WEBP"):
        raise ValueError("Photo must be JPEG, PNG or WEBP")
    img = img.convert("RGB")
    img.thumbnail((1024, 1024))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=70)          # no exif argument = metadata dropped
    return out.getvalue()


@csrf_exempt
@require_http_methods(["GET"])
def chat_messages(request):
    gate, error = _gate(request)
    if error:
        return error
    me = gate.presence
    thread = _thread_for(gate, request.GET.get("thread"))
    if not thread:
        return _err("Not found", 404)

    try:
        after = int(request.GET.get("after", 0) or 0)
    except ValueError:
        after = 0
    rows = list(thread.messages.filter(id__gt=after).select_related("sender")[:100])
    if rows:
        last_id = rows[-1].id
        field = "a_read" if thread.a_id == me.id else "b_read"
        if getattr(thread, field) < last_id:
            setattr(thread, field, last_id)
            thread.save(update_fields=[field])
    other = _other(thread, me)
    return JsonResponse({
        "status": thread.status,
        "peer_table": other.table.number,
        "peer_group": other.group,
        "messages": [
            {"id": m.id, "mine": m.sender_id == me.id, "text": m.text,
             "image": bool(m.image_data), "at": m.created.isoformat()}
            for m in rows
        ],
    })


@csrf_exempt
@require_http_methods(["POST"])
def chat_send(request):
    data = _body(request)
    if data is None:
        return _err("Invalid request")
    gate, error = _gate(request, data)
    if error:
        return error
    me = gate.presence
    thread = _thread_for(gate, data.get("thread"))
    if not thread:
        return _err("Not found", 404)
    if thread.status != "accepted":
        return _err("This chat is closed", 409)
    if _peer_gone(_other(thread, me)):
        return _err("The other table has left", 409)

    since = timezone.now() - timedelta(minutes=1)
    if ChatMessage.objects.filter(sender=me, created__gte=since).count() >= MAX_MSG_PER_MIN:
        return _err("Too many messages. Wait a moment.", 429)

    text = str(data.get("text", "")).strip()
    if len(text) > MAX_TEXT:
        return _err("Message is too long (max 500 characters)")

    image_bytes = None
    upload = request.FILES.get("image")
    if upload:
        if not gate.shop.chat_images_enabled:
            return _err("Photos are not allowed in this shop", 403)
        try:
            image_bytes = _clean_image(upload)
        except ValueError as exc:
            return _err(str(exc))

    if not text and not image_bytes:
        return _err("Write a message")

    msg = ChatMessage.objects.create(
        thread=thread, sender=me, text=text, image_data=image_bytes
    )
    thread.updated = timezone.now()
    thread.save(update_fields=["updated"])
    return JsonResponse({"id": msg.id}, status=201)


@csrf_exempt
@require_http_methods(["GET"])
def chat_image(request, message_id):
    gate, error = _gate(request)
    if error:
        return error
    msg = ChatMessage.objects.filter(id=message_id, thread__shop=gate.shop).select_related("thread").first()
    if not msg or not msg.image_data or gate.presence.id not in (msg.thread.a_id, msg.thread.b_id):
        return _err("Not found", 404)
    resp = HttpResponse(bytes(msg.image_data), content_type="image/jpeg")
    resp["Cache-Control"] = "private, no-store"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp
