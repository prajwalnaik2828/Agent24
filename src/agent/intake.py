"""Intake and document lifecycle management inside inbox folder."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Union

from agent.config import Config
from agent.errors import DataError
from agent.models import RunResult
from agent.states import State


def ingest_into_inbox(config: Union[Config, Path, str], source: str | Path) -> Path:
    """Ingest a renewal notice document into the inbox folder."""
    src_path = Path(source).resolve()
    if not src_path.is_file():
        raise DataError(f"file not found: {Path(source).name}")

    if isinstance(config, Config):
        inbox_resolved = config.inbox_dir.resolve()
    else:
        inbox_resolved = Path(config).resolve()

    inbox_resolved.mkdir(parents=True, exist_ok=True)

    try:
        src_path.relative_to(inbox_resolved)
        return src_path
    except ValueError:
        pass

    stem = src_path.stem
    suffix = src_path.suffix
    dest = inbox_resolved / f"{stem}{suffix}"
    counter = 1
    while dest.exists():
        dest = inbox_resolved / f"{stem}-{counter}{suffix}"
        counter += 1

    dest.write_bytes(src_path.read_bytes())
    return dest


def archive_document(config: Union[Config, Path, str], inbox_path: Path | str, result: RunResult) -> Path:
    """Move processed document from inbox into appropriate subfolder."""
    if isinstance(config, Config):
        inbox_resolved = config.inbox_dir.resolve()
    else:
        inbox_resolved = Path(config).resolve()

    inbox_file = Path(inbox_path)
    state_val = result.final_state.value if hasattr(result.final_state, "value") else str(result.final_state)

    if state_val in ("PREPARE", "DONE"):
        sub_name = "processed"
    elif state_val == "QUARANTINED":
        sub_name = "quarantine"
    else:
        sub_name = "failed"

    subfolder = inbox_resolved / sub_name
    subfolder.mkdir(parents=True, exist_ok=True)

    dest = subfolder / inbox_file.name
    if dest.exists():
        dest = subfolder / f"{inbox_file.stem}-{result.run_id}{inbox_file.suffix}"

    shutil.move(str(inbox_file), str(dest))
    return dest
