# Cricket API

A production‑ready API that scrapes live cricket data from Cricbuzz.  
Returns clean JSON for live matches, scorecards, and player statistics – compatible with Telegram bots and other applications.

## Features

- **Live matches** – currently live matches across all formats exposed by the provider.
- **Upcoming fixtures** – paginated upcoming fixtures across all formats exposed by the provider; coverage depends on Cricbuzz homepage listings.
- **Live score and scorecard** – separate compact live-summary and full scorecard endpoints for a given match ID.
- **Lightning fast** – in‑memory caching reduces load on Cricbuzz.
- **No environment variables** – everything is hardcoded; deploy anywhere.
- **Professional error handling** – graceful degradation with meaningful error messages.
- **CORS enabled** – can be called from any frontend.

## Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | API information and available endpoints. |
| `/health` | GET | Health check with uptime and version. |
| `/live-matches` | GET | Returns currently live matches across provider formats. |
| `/upcoming-matches?page=1&per_page=20` | GET | Paginated upcoming fixtures across provider formats with teams, format, start time, and ISO match date when available. `per_page` is capped at 50. |
| `/matches/{id}/live` | GET | Compact live summary with current score, run rate, current batter/bowler rows, latest ball commentary, estimated chase probability, and probability graph points where provider ball data is available. |
| `/matches/{id}/score` | GET | Full scorecard with all innings, complete batting/bowling tables, extras, fall of wickets, latest ball commentary, and estimated chase probability where supported. |
| `/matches/{id}/graphs?iid=1` | GET | Raw Cricbuzz provider graph payloads for overs, ball-by-ball events for the selected innings (`iid=1..4`), and partnerships. Values are passed through; this endpoint does not calculate graph data. |
| `/score?id={match_id}` | GET | Returns legacy score format (used by older bots). |
| `/score/live?id={match_id}` | GET | Returns detailed live score in a structured format. |

### Example Requests

```bash
curl https://your-domain.vercel.app/live-matches
curl 'https://your-domain.vercel.app/upcoming-matches?page=1&per_page=20'
curl https://your-domain.vercel.app/score?id=139318
curl https://your-domain.vercel.app/score/live?id=139318
curl https://your-domain.vercel.app/matches/139318/live
curl https://your-domain.vercel.app/matches/139318/score
curl 'https://your-domain.vercel.app/matches/139318/graphs?iid=1'
```

Deployment

1. Vercel (Recommended)

· Push this repository to GitHub.
· Import the project on Vercel.
· No environment variables needed – just deploy.

2. Docker

```bash
docker build -t cricket-api .
docker run -p 8000:8000 cricket-api
```

Or using docker‑compose:

```bash
docker-compose up -d
```

3. VPS / Bare Metal

· Install Python 3.11+ and pip.
· Clone the repository.
· Install dependencies: pip install -r requirements.txt
· Run with Gunicorn: gunicorn wsgi:app --bind 0.0.0.0:8000

Project Structure

```
cricket-api/
├── app/                # Application package
│   ├── __init__.py
│   ├── config.py       # Configuration (hardcoded)
│   ├── main.py         # Flask app and routes
│   ├── scraper.py      # Web scraping logic
│   └── utils.py        # Helpers (logging, responses)
├── wsgi.py             # Entry point for WSGI servers
├── vercel.json         # Vercel deployment config
├── requirements.txt    # Python dependencies
├── Dockerfile          # Container definition
├── docker-compose.yml  # Compose for local development
├── .gitignore          # Standard Python gitignore
└── README.md           # This file
```

Caching

Live fixture discovery reuses a successful scrape for 3 seconds and serializes concurrent cache misses, avoiding duplicate homepage requests. Live score endpoints remain independently fetched for fresher score data.

Error Handling

All errors return a consistent JSON structure:

```json
{
  "success": false,
  "code": 404,
  "error": "NOT_FOUND",
  "message": "No match found with id 12345"
}
```

## Live win probability and ball-by-ball graph

The live and scorecard endpoints include `win_probability`, `ball_by_ball`, and
`probability_timeline`. Commentary is fetched from Cricbuzz match-centre
`/api/mcenter/comm/{match_id}` and is best-effort; the scorecard remains available
if commentary is unavailable. Ball events are normalized with a stable event ID
when the provider supplies enough information. The probability timeline only
adds a point when commentary includes a cumulative innings score and wickets;
it never treats a single-ball run value as the innings total.

`win_probability` is explicitly marked `estimated` and currently applies to
limited-overs chases with a known target, innings, team names, and legal-ball
count. Test matches, unsupported formats, or incomplete data return `null` rather
than a fabricated probability. First-innings estimates use a conservative format
baseline and are especially low-confidence. The current lightweight
model is low-confidence and is not an official Cricbuzz prediction or a
statistically calibrated forecast.

## Cricbuzz automatic data recovery

This service uses Cricbuzz only; it does not call ESPN or any other cricket provider. When a match response contains null or empty fields, the recovery engine checks Cricbuzz match-commentary JSON and alternate Cricbuzz desktop/mobile scorecard, live-score, and match-facts pages. It merges recovered fields individually, preserves valid primary-source values, rejects pages whose canonical Match ID differs, and reports attempted sources, recovered fields, and unresolved fields in `data_recovery`. It never fabricates values.

## Termux Android + local PostgreSQL + BigDaddy push

The supported deployment for the BigDaddy integration is a single Android phone
running Termux. Cricbuzz is fetched by this Cricket API process; BigDaddy never
polls this API. Every discovered fixture, score transition, final result, and
pending webhook event is stored in the phone's local PostgreSQL database.

### Install on Termux

```bash
pkg update -y && pkg upgrade -y
pkg install -y git python postgresql
git clone https://github.com/sivaconsultancyin/cricket-api.git
cd cricket-api
bash .termux/install.sh
```

Edit `$HOME/.config/cricket-api/.env` and set:

- `BIGDADDY_WEBHOOK_URL` to the Render endpoint ending in `/api/cricket/providers/blacff07/webhook`.
- `BIGDADDY_WEBHOOK_SECRET` to the same long random secret configured on BigDaddy.
- Keep `BIGDADDY_WEBHOOK_ENABLED=0` until the BigDaddy receiver migration is applied and the receiver is deployed and verified. Only then explicitly set it to `1`.
- `DATABASE_URL` to the local Termux PostgreSQL database (the example uses the Termux user role).

Start the service:

```bash
bash .termux/run.sh
```

The run script starts local PostgreSQL and the Flask API/worker. PostgreSQL
initializes its schema automatically. The service refuses to start in Termux
mode if `DATABASE_URL` is missing or the database is unavailable. Keep Android
battery optimization disabled for Termux and use a Termux wakelock while the
phone is expected to collect live scores. The phone must have internet access;
when it is offline, pending webhook events remain in PostgreSQL and are retried
after connectivity returns.

### Local PostgreSQL data model

- `cricket_matches`, `cricket_teams`, `cricket_tournaments`, and
  `cricket_match_squads`: discovered fixture and reference data.
- `cricket_score_history` and `cricket_match_results`: every distinct score
  transition and the final result.
- `cricket_webhook_outbox` and `cricket_webhook_attempts`: durable signed
  delivery queue and retry history.
- `cricket_sync_checkpoints`: restart/reconciliation checkpoints.

Fixture updates and score transitions are committed to PostgreSQL before they
are eligible for delivery. Webhook events carry a unique event ID and per-match
sequence. Delivery uses HMAC-SHA256, fresh timestamps per attempt, PostgreSQL
row locks, and exponential retry. Scorecard events wait until their matching
live-score event is acknowledged. Restarting Termux does not discard pending
events.

### BigDaddy network contract

- Cricket API -> BigDaddy: HTTPS POST only.
- BigDaddy -> Cricket API: no HTTP GET, polling, or fallback requests.
- Fixture, live-score, and scorecard events are pushed by the Cricket API.
- BigDaddy verifies the HMAC signature, deduplicates event IDs, rejects stale
  sequence numbers, updates its transient score cache, and broadcasts to clients.
- BigDaddy does not store score snapshots or scorecards in Supabase. Its
  database retains only webhook idempotency metadata and the existing minimum
  match/bet references required by the application.

Do not commit the webhook secret or put it in source control.

License

MIT – feel free to use and modify.
```
Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```