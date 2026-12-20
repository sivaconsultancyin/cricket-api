from app.main import create_app, start_live_score_poller
from app.espn_provider import espn_blueprint

app = create_app()
app.register_blueprint(espn_blueprint)

# Render runs one Gunicorn worker; start the provider poller once per process.
start_live_score_poller()

if __name__ == "__main__":
    app.run()
