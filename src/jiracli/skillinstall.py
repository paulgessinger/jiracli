"""Discover and install the bundled agent skill without following foreign links."""

from enum import Enum
from pathlib import Path
import shutil
import tempfile

import typer


class Scope(str, Enum):
    user = "user"
    project = "project"


skills_cli = typer.Typer(help="List or install bundled agent skills.", no_args_is_help=True)


def bundled_skill() -> Path:
    path = Path(__file__).parent / "skills" / "jiracli"
    if not (path / "SKILL.md").is_file():
        raise OSError("No jiracli skill is bundled in this installation.")
    return path


def project_root(start: Path) -> Path:
    """Find a Git or jj root, falling back to the working directory."""
    start = start.resolve()
    for directory in (start, *start.parents):
        if (directory / ".git").exists() or (directory / ".jj").exists():
            return directory
    return start


def _check(path: Path, managed_target: Path, force: bool) -> None:
    if path.is_symlink():
        if path.resolve() != managed_target.resolve() and not force:
            raise ValueError(f"Refusing foreign symlink {path}; use --force to replace it.")
    elif path.exists():
        if not path.is_dir():
            raise ValueError(f"Refusing non-directory {path}.")
        if not (path / "SKILL.md").is_file() and not force:
            raise ValueError(f"Refusing directory without SKILL.md: {path}; use --force.")


def _remove(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def install_skill(
    root: Path, *, direct: bool = False, force: bool = False,
) -> list[Path]:
    """Replace skill directories; link Claude only when its root already exists."""
    source = bundled_skill()
    destination = root if direct else root / ".agents" / "skills" / "jiracli"
    alias = None if direct or not (root / ".claude").is_dir() else root / ".claude" / "skills" / "jiracli"
    # Never overwrite the installed package or its own parent directories.
    resolved_source, resolved_destination = source.resolve(), destination.resolve()
    if resolved_destination == resolved_source:
        return [destination]
    if resolved_destination in resolved_source.parents or resolved_source in resolved_destination.parents:
        raise ValueError("The destination must not overlap the bundled skill directory.")
    _check(destination, source, force)
    if alias is not None:
        _check(alias, destination, force)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Stage before removing an old version; old, dropped resources won't survive.
    with tempfile.TemporaryDirectory(prefix=".jiracli-skill-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "jiracli"
        shutil.copytree(source, staged)
        _remove(destination)
        staged.rename(destination)
    installed = [destination]
    if alias is not None:
        alias.parent.mkdir(parents=True, exist_ok=True)
        _remove(alias)
        try:
            alias.symlink_to(destination.resolve(), target_is_directory=True)
        except OSError:
            shutil.copytree(destination, alias)
        installed.append(alias)
    return installed


@skills_cli.command("list")
def list_skills() -> None:
    """Show bundled skills, including in editable installations."""
    try:
        typer.echo(f"jiracli\t{bundled_skill() / 'SKILL.md'}")
    except OSError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@skills_cli.command("install")
def install(
    scope: Scope = typer.Option(Scope.user, help="Install for the user or current project."),
    directory: Path | None = typer.Option(None, "--dir", help="Exact destination directory; no Claude link."),
    force: bool = typer.Option(False, help="Replace foreign symlinks or directories without SKILL.md."),
) -> None:
    """Install the skill; reinstall to update it after upgrading jiracli."""
    root = directory.expanduser().absolute() if directory is not None else (
        Path.home() if scope == Scope.user else project_root(Path.cwd())
    )
    try:
        installed = install_skill(root, direct=directory is not None, force=force)
    except (OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    for path in installed:
        typer.echo(f"Installed jiracli skill: {path}")
