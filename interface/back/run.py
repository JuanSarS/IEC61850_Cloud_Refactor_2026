from app import create_app

app = create_app()


if __name__ == "__main__":
    settings = app.config["settings"]
    app.run(host=settings.app_host, port=settings.app_port, debug=False, threaded=True)
