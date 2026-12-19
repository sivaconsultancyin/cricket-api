from app.main import create_app
from app.espn_provider import espn_blueprint

app = create_app()
app.register_blueprint(espn_blueprint)

if __name__ == "__main__":
    app.run()
