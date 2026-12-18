import sys
import httpx
import typer
from tqdm import tqdm
from openrec_cli_package.db import init_db, openrec_db
from openrec_cli_package.sync import get_cursor, run_sync
from openrec_cli_package.http import get_client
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
def train(
    project_id: str = typer.Option(...)
):
    """Train the model on the local cache"""
    typer.echo(f"Training project {project_id}")

@app.command()
def push(
    project_id: str = typer.Option(...)
):
    """Push generated recommendations to the server"""
    typer.echo(f"Pushing project {project_id}")

@app.command()
def init(
    db_path: str = typer.Option("openrec.db", help="Path to the local SQLite file")
):
    """Create the local SQLite database and tables"""
    init_db(db_path)
    typer.echo(f"Initialized database at {db_path}")
