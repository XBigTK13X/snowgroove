# Server API integration tests

Run the suite from `web-server/` with uv.

```sh
uv run --frozen python -m pytest tests
```

The tests use FastAPI's in-process client, the login and API routers, and a
fresh in-memory SQLite database per test. They use synthetic catalog entries
and run without PostgreSQL, RabbitMQ, media files, or playback devices.
