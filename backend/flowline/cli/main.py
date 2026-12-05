"""FlowLine command line interface (Phase 0 subset)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from flowline import __version__
from flowline.core.config import load_config
from flowline.core.errors import ConfigurationError

app = typer.Typer(help="FlowLine DFIR pipeline.", no_args_is_help=True)
config_app = typer.Typer(help="Configuration commands.", no_args_is_help=True)
engines_app = typer.Typer(help="Engine commands.", no_args_is_help=True)
app.add_typer(config_app, name="config")
app.add_typer(engines_app, name="engines")

ConfigDir = Annotated[
    Path,
    typer.Option(
        "--config-dir",
        envvar="FLOWLINE_CONFIG_DIR",
        help="Directory containing the FlowLine YAML configuration files.",
        file_okay=False,
    ),
]


@app.command()
def version() -> None:
    """Print the FlowLine version."""
    typer.echo(__version__)


@config_app.command("validate")
def config_validate(config_dir: ConfigDir = Path("config")) -> None:
    """Validate every configuration file and their cross-references."""
    try:
        cfg = load_config(config_dir)
    except ConfigurationError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    enabled = sum(1 for e in cfg.engines.engines if e.enabled)
    typer.echo(
        f"configuration valid: {len(cfg.engines.engines)} engines declared ({enabled} enabled), "
        f"{len(cfg.profiles.profiles)} profiles, "
        f"{len(cfg.artifact_mapping.families)} artifact families"
    )


@engines_app.command("list")
def engines_list(config_dir: ConfigDir = Path("config")) -> None:
    """List declared engines and their honest integration status (from configuration)."""
    try:
        cfg = load_config(config_dir)
    except ConfigurationError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    for engine in cfg.engines.engines:
        state = "enabled" if engine.enabled else "disabled"
        typer.echo(
            f"{engine.id:<15} {engine.integration_status.value:<13} {state:<9} {engine.name}"
        )


if __name__ == "__main__":
    app()
