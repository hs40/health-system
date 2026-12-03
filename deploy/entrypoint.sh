#!/bin/sh
set -eu

cd /app/backend
python -m app.db.migrate
exec supervisord -n -c /etc/supervisor/supervisord.conf
