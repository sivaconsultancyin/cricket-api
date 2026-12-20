"""Gunicorn settings for the constrained Render web instance.

Use a single process with a small thread pool: this keeps memory use bounded
while allowing lightweight health checks to run while a request is waiting on
the upstream Cricbuzz network.
"""

worker_class = "gthread"
workers = 1
threads = 4
timeout = 60
graceful_timeout = 30
keepalive = 5
accesslog = "-"
errorlog = "-"
loglevel = "info"
