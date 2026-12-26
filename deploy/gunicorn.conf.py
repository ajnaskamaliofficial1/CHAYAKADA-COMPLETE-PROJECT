# gunicorn settings: 3 workers is plenty for a small/medium tea-shop platform
bind = "127.0.0.1:8001"          # nginx talks to this; never expose it directly
workers = 3
timeout = 30
accesslog = "-"
errorlog = "-"
