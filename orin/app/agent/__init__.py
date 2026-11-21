import math
import time

import click
from flask.cli import AppGroup

from ..extensions import db
from .provider import Provider
from .routes import agent_bp
from .worker import work_one


agent_cli = AppGroup("agent", help="Run the document research agent.")


@agent_cli.command("work")
@click.option("--poll-seconds", type=click.FloatRange(min=0, min_open=True), default=1.0, show_default=True)
def work(poll_seconds: float) -> None:
    if not math.isfinite(poll_seconds):
        raise click.BadParameter("must be finite", param_hint="--poll-seconds")
    if db.engine.dialect.name != "postgresql":
        raise click.ClickException("The agent worker requires PostgreSQL.")
    try:
        provider = Provider.from_environment()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None
    while True:
        if not work_one(provider):
            time.sleep(poll_seconds)


def init_agent(app) -> None:
    app.register_blueprint(agent_bp, url_prefix="/api/v1/agent")
    app.cli.add_command(agent_cli)
