from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.paths import validate_session_id

_REGION_ID = re.compile(r"^region-[a-f0-9]{12}$")


class RegionStore:
    """Store output-bound region handles shared by CLI and MCP clients in this login."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._ensure_root()

    def create(
        self,
        *,
        target: str,
        display_name: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        _validate_target(target)
        region_id = f"region-{uuid4().hex[:12]}"
        record = {
            "region_id": region_id,
            "target": target,
            "display_name": display_name,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        }
        self._write_record(record)
        return record

    def list(self, *, target: str | None = None) -> list[dict[str, Any]]:
        if target is not None:
            _validate_target(target)
        records = [self._read_record(path) for path in sorted(self.root.glob("region-*.json"))]
        return [record for record in records if target is None or record["target"] == target]

    def get(self, region_id: str) -> dict[str, Any]:
        path = self._path(region_id)
        try:
            return self._read_record(path)
        except FileNotFoundError as exc:
            raise InteractionError(
                "region_not_found",
                "The requested desktop region does not exist.",
                details={"region_id": region_id},
            ) from exc

    def delete(self, region_id: str) -> None:
        path = self._path(region_id)
        try:
            path.unlink()
        except FileNotFoundError as exc:
            raise InteractionError(
                "region_not_found",
                "The requested desktop region does not exist.",
                details={"region_id": region_id},
            ) from exc
        except OSError as exc:
            raise InteractionError(
                "region_unavailable",
                "Could not remove the desktop region record.",
                details={"region_id": region_id, "reason": str(exc)},
            ) from exc

    def _path(self, region_id: str) -> Path:
        if not isinstance(region_id, str) or not _REGION_ID.fullmatch(region_id):
            raise InteractionError(
                "invalid_region_id",
                "The region ID is not a managed desktop region reference.",
                details={"region_id": region_id},
            )
        return self.root / f"{region_id}.json"

    def _write_record(self, record: dict[str, Any]) -> None:
        destination = self._path(str(record["region_id"]))
        temporary_path: Path | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".region-",
                suffix=".tmp",
                dir=self.root,
            )
            temporary_path = Path(temporary_name)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(record, output, ensure_ascii=False, sort_keys=True)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, destination)
        except OSError as exc:
            raise InteractionError(
                "region_unavailable",
                "Could not save the desktop region record.",
                details={"region_id": record["region_id"], "reason": str(exc)},
            ) from exc
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _read_record(self, path: Path) -> dict[str, Any]:
        try:
            with path.open(encoding="utf-8") as source:
                record = json.load(source)
        except FileNotFoundError:
            raise
        except (OSError, json.JSONDecodeError) as exc:
            raise InteractionError(
                "region_record_invalid",
                "A saved desktop region record could not be read.",
                details={"path": str(path), "reason": str(exc)},
            ) from exc
        if not isinstance(record, dict):
            raise _invalid_record(path)
        try:
            region_id = record["region_id"]
            target = record["target"]
            display_name = record["display_name"]
            x, y, width, height = (
                record["x"],
                record["y"],
                record["width"],
                record["height"],
            )
            if (
                not isinstance(region_id, str)
                or not _REGION_ID.fullmatch(region_id)
                or path.name != f"{region_id}.json"
                or not isinstance(display_name, str)
                or not display_name
                or any(type(value) is not int for value in (x, y, width, height))
                or x < 0
                or y < 0
                or width < 1
                or height < 1
            ):
                raise _invalid_record(path)
            _validate_target(target)
        except (KeyError, InteractionError) as exc:
            if isinstance(exc, InteractionError):
                raise _invalid_record(path) from exc
            raise _invalid_record(path) from exc
        return {
            "region_id": region_id,
            "target": target,
            "display_name": display_name,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        }

    def _ensure_root(self) -> None:
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            root_stat = self.root.lstat()
        except OSError as exc:
            raise InteractionError(
                "region_unavailable",
                "Could not create the private desktop region directory.",
                details={"path": str(self.root), "reason": str(exc)},
            ) from exc
        if (
            not stat.S_ISDIR(root_stat.st_mode)
            or stat.S_ISLNK(root_stat.st_mode)
            or root_stat.st_uid != os.getuid()
            or stat.S_IMODE(root_stat.st_mode) & 0o077
        ):
            raise InteractionError(
                "unsafe_region_directory",
                "The desktop region directory must be a private directory owned by this user.",
                details={"path": str(self.root)},
            )


def _validate_target(target: object) -> None:
    if target == "user-desktop":
        return
    if not isinstance(target, str):
        raise InteractionError(
            "invalid_region_target",
            "A region must be bound to user-desktop or a managed private session.",
        )
    try:
        validate_session_id(target)
    except InteractionError as exc:
        raise InteractionError(
            "invalid_region_target",
            "A region must be bound to user-desktop or a managed private session.",
            details={"target": target},
        ) from exc


def _invalid_record(path: Path) -> InteractionError:
    return InteractionError(
        "region_record_invalid",
        "A saved desktop region record has an invalid shape.",
        details={"path": str(path)},
    )
