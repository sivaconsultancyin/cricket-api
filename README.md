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
| `/dashboard` | GET | Mobile-friendly local dashboard with Upcoming, Live, and Complete tabs. |
| `/api/local-matches?status=live` | GET | Read locally stored matches without extra Cricbuzz requests. `status` supports `upcoming`, `live`, and `complete`. |
| `/api/admin/catalog` | GET | Return all locally discovered provider fixtures and the saved Admin score-selection rules. |
| `/api/admin/selection` | POST | Save selected formats, tournaments, and/or exact Match IDs. Only matching live fixtures are score-polled. |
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

## Termux Android + local PostgreSQL + compact HTTPS push

The supported Termux deployment stores cricket data on the Android phone.
Cricbuzz is the only provider. BigDaddy never polls this API. When the HTTPS
sender is explicitly enabled, the first Start action sends match ID and team
names once. Later pushes happen only when the score metrics change and contain
only score, run rate, wicket rate, strike rate, and win probability. The JSON
envelope is gzip-compressed; failed events remain in the PostgreSQL outbox for
retry. Requests are signed with HMAC-SHA256 and a timestamp.

### Install on Termux

```bash
pkg update -y && pkg upgrade -y
pkg install -y git python postgresql
git clone https://github.com/sivaconsultancyin/cricket-api.git
cd cricket-api
bash .termux/install.sh
```

Set `DATABASE_URL` in `$HOME/.config/cricket-api/.env` to the local Termux
PostgreSQL database (the example uses the Termux user role). After the BigDaddy
receiver is deployed, set `BIGDADDY_WEBHOOK_ENABLED=1`,
`BIGDADDY_WEBHOOK_URL=https://...`, and the same long random
`BIGDADDY_WEBHOOK_SECRET` that will be configured on BigDaddy. Keep the flag
at 0 until that receiver is deployed.

Start the service:

```bash
bash .termux/run.sh
```

Open `http://127.0.0.1:5000/dashboard` in your Android browser to view the local dashboard. The **Admin** tab lets you select formats, tournaments/series, or individual Match IDs. The provider catalog is retained without global format/tournament exclusions; only selected live matches are sent to the score poller. If nothing is selected, no live match score polling starts. It reads the local PostgreSQL database and does not make browser-side Cricbuzz requests. The run script starts local PostgreSQL and the Flask API/worker. PostgreSQL
initializes its schema automatically. The service refuses to start in Termux
mode if `DATABASE_URL` is missing or the database is unavailable. Keep Android
battery optimization disabled for Termux and use a Termux wakelock while the
phone is expected to collect live scores. The phone must have internet access;
when it is offline, provider polling resumes after connectivity returns.

### Local PostgreSQL data model

- `cricket_matches`, `cricket_teams`, `cricket_tournaments`, and
  `cricket_match_squads`: discovered fixture and reference data.
- `cricket_score_history` and `cricket_match_results`: distinct score
  transitions and final results.
- `cricket_sync_checkpoints`: restart/reconciliation checkpoints.
- Legacy `cricket_webhook_outbox` and `cricket_webhook_attempts` tables may
  remain in the schema for compatibility, but the Termux launcher does not
  enqueue or deliver new webhook events.

Live score polling runs in the background worker; upcoming fixtures refresh
hourly; stale/completed matches are not continuously polled. Scorecards are
stored with the local score snapshots in PostgreSQL. No BigDaddy network
delivery is part of this local-only setup.

Do not commit database credentials or other secrets to source control.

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