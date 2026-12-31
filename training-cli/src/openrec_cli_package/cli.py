import sys
import httpx
import typer
from pathlib import Path
from tqdm import tqdm
from openrec_cli_package.db import init_db, openrec_db
from openrec_cli_package.sync import run_sync
from openrec_cli_package.http import get_client, prompt_login, login, request_regeneration, create_or_update_env, describe_http_error
from openrec_cli_package.ml_commands import register
from dotenv import load_dotenv

load_dotenv()

app = typer.Typer(help="openrec training CLI")

@app.command()
def sync(
    project_id: str = typer.Option(..., help="Project to sync"),
    server_url: str = typer.Option("http://127.0.0.1:4002", envvar="OPENREC_SERVER_URL"),
    db_path: str = typer.Option("openrec.db", envvar="OPENREC_DB_PATH"),
    limit: int = typer.Option(500, envvar="OPENREC_SYNC_LIMIT"),
):
    """Pull new interaction events from the ingestion server"""
    if limit > 500:
        typer.echo(f"{limit} limit is too large, adjusting to 500...", err=True)
        limit = 500

    with openrec_db(db_path) as conn:
        typer.echo(f"Syncing project {project_id} from {server_url}...", err=True)
        client = get_client(server_url)
        try:
            with tqdm(unit="evt", desc="Syncing", colour="green",
                      dynamic_ncols=True, disable=None, file=sys.stderr) as pbar:
                new_total = 0

                def on_page(fetched: int, new: int):
                    nonlocal new_total
                    new_total += new
                    pbar.update(fetched)
                    pbar.set_postfix(new=new_total, refresh=True)

                result = run_sync(conn, client, project_id, limit, on_page=on_page)
        except (httpx.HTTPError, ValueError) as exc:
            typer.secho(f"Sync failed: {exc}", fg="red", err=True)
            raise typer.Exit(code=1)
        finally:
            client.close()

    typer.secho(
        f"✔ Synced {result['fetched']} events ({result['new']} new) in {result['pages']} pages",
        fg="green",
    )

@app.command()
def init(
    db_path: str = typer.Option("openrec.db", help="Path to the local SQLite file")
):
    """Create the local SQLite database and tables"""
    init_db(db_path)
    typer.echo(f"Initialized database at {db_path}")

@app.command()
def regenerate_credentials(
    server_url: str = typer.Option("http://127.0.0.1:4002", envvar="OPENREC_SERVER_URL"),
):
    """Sign in with your account and regenerate the API key and secret in your .env file"""
    email, password = prompt_login()      # prompts first, so the bar never draws over them

    steps = ("Signing in", "Requesting new credentials", "Saving to .env")
    client = None
    try:
        with tqdm(total=len(steps), colour="green", file=sys.stderr, disable=None, dynamic_ncols=True,
                  bar_format="{desc:<28} {bar} {n_fmt}/{total_fmt}") as bar:
            bar.set_description_str(steps[0])
            client = login(server_url, email, password)
            bar.update(1)

            bar.set_description_str(steps[1])
            api_key, api_secret, message = request_regeneration(client)
            bar.update(1)

            bar.set_description_str(steps[2])
            create_or_update_env(api_key, api_secret)
            bar.update(1)
            bar.set_description_str("Done")
    except httpx.HTTPError as exc:
        typer.secho(f"Could not regenerate credentials: {describe_http_error(exc)}", fg="red", err=True)
        raise typer.Exit(code=1)
    finally:
        if client is not None:
            client.close()

    typer.secho(f"✔ {message}", fg="green")
    typer.echo(f"New API key and secret saved to {Path.cwd() / '.env'}")

register(app, sync_fn=sync)
