"""Tiny rate limiter (no extra software needed).

Uses Django's cache. In production with several gunicorn workers the default
in-memory cache is per-worker (limits become looser); set CACHE_URL to a shared
cache (e.g. Redis) for exact limits. It still stops casual abuse either way.
"""
from django.conf import settings
from django.core.cache import cache


def client_ip(request):
    """Real visitor address. X-Forwarded-For is only trusted when TRUST_PROXY=1
    (i.e. you really run behind nginx); otherwise anyone could fake it."""
    if getattr(settings, "TRUST_PROXY", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:45]
    return request.META.get("REMOTE_ADDR", "")[:45]


def hit(key, seconds):
    """Count one event under `key`; returns the new count within the window."""
    key = "thr:" + key
    if cache.add(key, 1, seconds):
        return 1
    try:
        return cache.incr(key)
    except ValueError:                      # expired between add and incr
        cache.set(key, 1, seconds)
        return 1


def count(key):
    return cache.get("thr:" + key, 0)


def clear(key):
    cache.delete("thr:" + key)
