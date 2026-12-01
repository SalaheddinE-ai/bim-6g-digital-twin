"""Measurement CSV import, validation and storage.

CSV (header required, comma separated, UTF-8). Column names are case-insensitive; aliases accepted:
    x_m (x), y_m (y), z_m (z, height_m)            - metres, M02 mesh frame
    rss_dbm (rssi_dbm, value_dbm, prx_dbm, rss)    - received power, dBm
    optional: uncertainty_db, timestamp, device

Storage: storage/measurements/<building_id>/<set_id>/{measurement_set.json, measurements.csv}
The stored CSV is normalised (canonical column names, accepted rows only); the original file's name and
SHA-256 are kept in the provenance.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from .schemas import Measurement, MeasurementIssue, MeasurementKind, MeasurementSet, RejectedRow

ALIASES = {
    "x_m": ("x_m", "x"),
    "y_m": ("y_m", "y"),
    "z_m": ("z_m", "z", "height_m"),
    "rss_dbm": ("rss_dbm", "rssi_dbm", "value_dbm", "prx_dbm", "rss"),
    "uncertainty_db": ("uncertainty_db",),
    "timestamp": ("timestamp",),
    "device": ("device",),
}
REQUIRED = ("x_m", "y_m", "z_m", "rss_dbm")
COLUMNS = ("x_m", "y_m", "z_m", "rss_dbm", "uncertainty_db", "timestamp", "device")
SET_FILE = "measurement_set.json"


class MeasurementError(ValueError):
    """The file cannot be used at all (no header, missing required column, nothing valid)."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_csv(text: str) -> tuple[list[Measurement], list[RejectedRow], int]:
    """Return (accepted, rejected, n_rows). Row-level problems reject the row, never the file."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise MeasurementError("CSV has no header")
    present = {f.strip().lower(): f for f in reader.fieldnames if f}
    colmap: dict[str, str] = {}
    for canon, names in ALIASES.items():
        hit = next((present[n] for n in names if n in present), None)
        if hit:
            colmap[canon] = hit
    missing = [c for c in REQUIRED if c not in colmap]
    if missing:
        raise MeasurementError(f"missing required column(s) {missing}; header: {list(reader.fieldnames)}")
    accepted: list[Measurement] = []
    rejected: list[RejectedRow] = []
    n = 0
    for i, row in enumerate(reader, start=1):
        n += 1
        try:
            vals = {}
            for canon, col in colmap.items():
                raw = (row.get(col) or "").strip()
                if canon in ("timestamp", "device"):
                    vals[canon] = raw or None
                elif raw == "":
                    if canon in REQUIRED:
                        raise ValueError(f"empty {canon}")
                    vals[canon] = None
                else:
                    vals[canon] = float(raw)
            accepted.append(Measurement(**vals))
        except (ValueError, ValidationError) as exc:
            msg = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
            rejected.append(RejectedRow(row=i, reason=msg))
    return accepted, rejected, n


def to_csv(measurements: list[Measurement]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for m in measurements:
        w.writerow([repr(m.x_m), repr(m.y_m), repr(m.z_m), repr(m.rss_dbm),
                    "" if m.uncertainty_db is None else repr(m.uncertainty_db), m.timestamp or "", m.device or ""])
    return buf.getvalue()


def new_set_id(kind: MeasurementKind, payload: bytes) -> str:
    return f"meas_{kind}_{datetime.now(UTC):%Y%m%dT%H%M%S%f}_{_sha256(payload)[:8]}"


def save_set(storage_root: str | Path, mset: MeasurementSet,
             measurements: list[Measurement]) -> tuple[MeasurementSet, Path]:
    d = Path(storage_root) / "measurements" / mset.building_id / mset.set_id
    d.mkdir(parents=True, exist_ok=False)
    data = to_csv(measurements).encode("utf-8")
    (d / mset.file).write_bytes(data)
    mset = mset.model_copy(update={"file_sha256": _sha256(data)})
    (d / SET_FILE).write_text(mset.model_dump_json(indent=2), encoding="utf-8")
    return mset, d


def import_csv(storage_root: str | Path, csv_path: str | Path, *, building_id: str, kind: MeasurementKind,
               source: str, tx_id: str, frequency_hz: float, description: str = "",
               max_rejected_fraction: float = 0.5) -> tuple[MeasurementSet, Path]:
    raw = Path(csv_path).read_bytes()
    accepted, rejected, n = parse_csv(raw.decode("utf-8-sig"))
    if not accepted:
        raise MeasurementError(f"no valid row in {csv_path} ({len(rejected)} rejected)")
    issues = []
    if rejected:
        sev = "ERROR" if len(rejected) / max(n, 1) > max_rejected_fraction else "WARNING"
        issues.append(MeasurementIssue(severity=sev, code="ROWS_REJECTED",
                                       message=f"{len(rejected)}/{n} rows rejected"))
        if sev == "ERROR":
            raise MeasurementError(f"{len(rejected)}/{n} rows rejected (> {max_rejected_fraction:.0%}); "
                                   f"first: row {rejected[0].row}: {rejected[0].reason}")
    mset = MeasurementSet(
        set_id=new_set_id(kind, raw), building_id=building_id, kind=kind, source=source,
        description=description, tx_id=tx_id, frequency_hz=frequency_hz,
        created_utc=datetime.now(UTC).isoformat(timespec="seconds"), n_rows=n, n_accepted=len(accepted),
        n_rejected=len(rejected), rejected=rejected[:200], issues=issues,
        provenance={"original_file": Path(csv_path).name, "original_sha256": _sha256(raw)},
    )
    return save_set(storage_root, mset, accepted)


def load_set(storage_root: str | Path, set_id: str) -> tuple[MeasurementSet, list[Measurement]]:
    hits = list((Path(storage_root) / "measurements").glob(f"*/{set_id}/{SET_FILE}"))
    if not hits:
        raise FileNotFoundError(f"measurement set {set_id} not found")
    d = hits[0].parent
    mset = MeasurementSet.model_validate_json((d / SET_FILE).read_text(encoding="utf-8"))
    data = (d / mset.file).read_bytes()
    if mset.file_sha256 and _sha256(data) != mset.file_sha256:
        raise MeasurementError(f"{set_id}: measurements.csv was modified after import (hash mismatch)")
    accepted, rejected, _ = parse_csv(data.decode("utf-8"))
    if rejected:
        raise MeasurementError(f"{set_id}: stored file has invalid rows")
    return mset, accepted


def list_sets(storage_root: str | Path, building_id: str | None = None) -> list[MeasurementSet]:
    pat = f"{building_id or '*'}/*/{SET_FILE}"
    out = [MeasurementSet.model_validate(json.loads(p.read_text(encoding="utf-8")))
           for p in (Path(storage_root) / "measurements").glob(pat)]
    return sorted(out, key=lambda m: m.created_utc)
