from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import httpx
import typer
from rich.console import Console

from ..async_typer import AsyncTyper
from ..ctl import config
from ..ctl.parameters import CONFIG_PARAM
from ..ctl.utils import catch_exception

app = AsyncTyper()
console = Console()
err_console = Console(stderr=True)


@app.callback()
def callback() -> None:
    """Browse and download schemas from the Infrahub Marketplace."""


def _parse_identifier(identifier: str) -> tuple[str, str]:
    """Validate and split a 'namespace/name' identifier."""
    parts = identifier.split("/")
    if len(parts) != 2 or not all(parts):
        console.print(f"[red]Invalid identifier '{identifier}'. Expected format: namespace/name")
        raise typer.Exit(1)
    return parts[0], parts[1]


async def _fetch_schema(
    client: httpx.AsyncClient,
    base_url: str,
    namespace: str,
    name: str,
    version: str | None,
    output_dir: Path,
    stdout: bool,
) -> None:
    """Fetch a single schema, writing to disk or stdout depending on `stdout`."""
    if version:
        url = f"{base_url}/api/v1/schemas/{namespace}/{name}/versions/{version}/download"
    else:
        url = f"{base_url}/api/v1/schemas/{namespace}/{name}/download"

    resp = await client.get(url)
    if resp.status_code == 404:
        detail = "not found"
        with contextlib.suppress(Exception):
            detail = resp.json().get("detail", detail)
        err_console.print(f"[red]Error: {detail}")
        raise typer.Exit(1)
    resp.raise_for_status()

    resolved_version = version or resp.headers.get("x-schema-version", "latest")

    if stdout:
        sys.stdout.write(resp.text)
        if not resp.text.endswith("\n"):
            sys.stdout.write("\n")
        err_console.print(f"[green]Fetched {namespace}/{name} v{resolved_version}")
        return

    filename = f"{namespace}-{name}-{resolved_version}.yml"
    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / filename
    file_path.write_text(resp.text, encoding="utf-8")

    console.print(f"[green]Downloaded {namespace}/{name} v{resolved_version} -> {file_path}")


async def _fetch_collection(
    client: httpx.AsyncClient,
    base_url: str,
    namespace: str,
    name: str,
    output_dir: Path,
    stdout: bool,
) -> None:
    """Fetch all schemas in a collection, writing to disk or stdout depending on `stdout`."""
    url = f"{base_url}/api/v1/collections/{namespace}/{name}/download"
    resp = await client.get(url)
    if resp.status_code == 404:
        detail = "not found"
        with contextlib.suppress(Exception):
            detail = resp.json().get("detail", detail)
        err_console.print(f"[red]Error: {detail}")
        raise typer.Exit(1)
    resp.raise_for_status()

    data = resp.json()
    meta = data["collection"]
    schemas = data["schemas"]
    skipped = meta.get("skipped", [])

    if stdout:
        for index, schema in enumerate(schemas):
            content = schema["content"]
            if index > 0 and not content.lstrip().startswith("---"):
                sys.stdout.write("---\n")
            sys.stdout.write(content)
            if not content.endswith("\n"):
                sys.stdout.write("\n")
            err_console.print(f"[green]Fetched {schema['namespace']}/{schema['name']} v{schema['semver']}")
    else:
        output_dir.mkdir(parents=True, exist_ok=True)
        for schema in schemas:
            file_path = output_dir / schema["filename"]
            file_path.write_text(schema["content"], encoding="utf-8")
            console.print(
                f"[green]Downloaded {schema['namespace']}/{schema['name']} v{schema['semver']} -> {file_path}"
            )

    status_console = err_console if stdout else console
    for item in skipped:
        status_console.print(f"[yellow]Skipped {item['namespace']}/{item['name']}: {item['reason']}")
    status_console.print(
        f"\n[green]Collection {namespace}/{name}: {meta['downloaded_count']}/{meta['schema_count']} schemas downloaded"
    )


@app.command()
@catch_exception(console=console)
async def get(
    identifier: str = typer.Argument(help="Schema or collection identifier in namespace/name format"),
    version: str | None = typer.Option(
        None, "--version", "-v", help="Specific schema version (semver). Default: latest published."
    ),
    collection: bool = typer.Option(
        False, "--collection", "-c", help="Fetch all schemas in a collection instead of a single schema."
    ),
    stdout: bool = typer.Option(
        False,
        "--stdout",
        "-s",
        help="Print content to stdout instead of writing to disk. Status messages go to stderr.",
    ),
    output_dir: Path = typer.Option(Path("schemas"), "--output-dir", "-o", help="Directory to save downloaded files."),
    marketplace_url: str | None = typer.Option(
        None,
        "--marketplace-url",
        help="Base URL of the Infrahub Marketplace. Overrides configuration and environment values.",
    ),
    _: str = CONFIG_PARAM,
) -> None:
    """Fetch a schema or collection from the Infrahub Marketplace."""
    namespace, name = _parse_identifier(identifier)

    resolved_url = marketplace_url or config.SETTINGS.active.marketplace_url
    base_url = resolved_url.rstrip("/")

    async with httpx.AsyncClient(follow_redirects=True) as client:
        if collection:
            if version:
                err_console.print("[yellow]Warning: --version is ignored when fetching a collection.")
            await _fetch_collection(client, base_url, namespace, name, output_dir, stdout)
        else:
            await _fetch_schema(client, base_url, namespace, name, version, output_dir, stdout)
