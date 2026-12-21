# Cricket API

A production-ready API that scrapes live cricket data from Cricbuzz and returns clean JSON for live matches, scorecards, and player statistics.

## Features

- Live matches across provider formats.
- Upcoming fixtures across provider formats.
- Detailed match scorecards.
- In-memory fixture caching and bounded concurrent score polling.
- Optional signed score-change webhook delivery to BigDaddy.

## Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | API information and available endpoints. |
| `/health` | GET | Health check. |
| `/live-matches` | GET | Currently live matches. |
| `/upcoming-matches?page=1&per_page=20` | GET | Paginated upcoming fixtures. |
| `/matches/{id}/live` | GET | Detailed live score. |
| `/matches/{id}/score` | GET | Detailed scorecard. |
| `/score?id={id}` | GET | Legacy score response. |
| `/score/live?id={id}` | GET | Legacy live score response. |

## BigDaddy score push (optional)

Set these environment variables on the Cricket API service:

- `BIGDADDY_WEBHOOK_URL=https://<bigdaddy-backend>/api/cricket/providers/blacff07/webhook`
- `BIGDADDY_WEBHOOK_SECRET=<same-random-secret-configured-on-BigDaddy>`

The provider continues polling Cricbuzz internally. It sends a signed HTTP POST to BigDaddy only when a match's normalized score payload changes. The request includes `X-Cricket-Timestamp` and `X-Cricket-Signature: sha256=<hex>`. BigDaddy verifies the HMAC-SHA256 signature and timestamp before accepting the event. Failed deliveries are retried on the next score poll. If either variable is absent, webhook delivery is disabled and existing GET endpoints continue to work.

Do not commit the webhook secret or paste it into source control.

## Deployment

Install dependencies with `pip install -r requirements.txt`, then run `gunicorn wsgi:app --bind 0.0.0.0:$PORT`.

The project is MIT licensed.
