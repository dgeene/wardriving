"""ASGI entry point; see README for the private-localhost Uvicorn command."""
from wardriving.app import create_app
from wardriving.inspect import main  # compatibility for the original inspection command

app = create_app()  # no database/storage work until ASGI lifespan startup

if __name__ == '__main__':
    from wardriving.inspect import cli
    raise SystemExit(cli())
