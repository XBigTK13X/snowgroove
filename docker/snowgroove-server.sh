#! /bin/bash

echo "Updating the database with the latest schema"
uv run alembic -c /app/docker/alembic.ini upgrade head
rabbitmqctl add_user snowgroove snowgroove
rabbitmqctl set_user_tags snowgroove administrator
rabbitmqctl set_permissions -p / snowgroove ".*" ".*" ".*"

echo "Launching the web api"
exec uv run uvicorn bin.server:app \
  --host 0.0.0.0 \
  --port 10063 \
  --timeout-keep-alive 15 \
  --log-config /app/docker/uvicorn-log.yaml