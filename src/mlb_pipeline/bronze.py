"""Writing raw payloads to the bronze layer.

Bronze is gzipped JSON, partitioned so a single game (or date, for control
tables) can be re-pulled cheaply. Layout matches docs/architecture.md
Appendix A.3:

    lake/bronze/savant_gf/game_pk=<id>/data.json.gz
    lake/bronze/statsapi_schedule/date=<YYYY-MM-DD>/data.json.gz
    lake/bronze/savant_bat/game_pk=<id>/data.csv.gz    (raw CSV bytes)
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from mlb_pipeline.config import BRONZE_ROOT


def partition_dir(source: str, **partition: str) -> Path:
    key, value = next(iter(partition.items()))
    return BRONZE_ROOT / source / f"{key}={value}"


def partition_exists(source: str, filename: str = "data.json.gz", **partition: str) -> bool:
    return (partition_dir(source, **partition) / filename).exists()


def write_json_gz(directory: Path, payload: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "data.json.gz"
    tmp_path = path.with_suffix(".json.gz.tmp")
    with gzip.open(tmp_path, "wt", encoding="utf-8") as f:
        json.dump(payload, f)
    tmp_path.replace(path)  # atomic on POSIX and Windows
    return path


def write_bytes_gz(directory: Path, payload: bytes, filename: str) -> Path:
    """Land a non-JSON payload (Savant's CSV) byte-for-byte, gzipped."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    tmp_path = path.with_name(path.name + ".tmp")
    with gzip.open(tmp_path, "wb") as f:
        f.write(payload)
    tmp_path.replace(path)
    return path


def read_json_gz(path: Path) -> Any:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)
