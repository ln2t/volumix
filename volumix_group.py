"""Aggregate FreeSurfer statistics without running FreeSurfer."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import re
import sys
from pathlib import Path
from urllib.parse import quote

VERSION = "0.2.1"
LOG = logging.getLogger("volumix")
LABEL = re.compile(r"^[A-Za-z0-9]+$")
SUBJECT = re.compile(r"^sub-([A-Za-z0-9]+)(?:_ses-([A-Za-z0-9]+))?$")
SESSION = re.compile(r"^ses-([A-Za-z0-9]+)$")


def _encoded(value: str) -> str:
    encoded = quote(value, safe="-+")
    return re.sub(r"^_+|_+$|_{2,}", lambda match: "%5F" * len(match.group()), encoded)


def _number(value: str, path: Path, context: str) -> str:
    try:
        numeric = float(value)
    except ValueError as exc:
        raise ValueError(f"{path}: non-numeric {context}: {value!r}") from exc
    if math.isnan(numeric):
        return "n/a"
    if not math.isfinite(numeric):
        raise ValueError(f"{path}: non-finite {context}: {value!r}")
    return value


def _read_tsv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        fields = reader.fieldnames or []
        if not fields or any(not field for field in fields) or len(fields) != len(set(fields)):
            raise ValueError(f"{path}: missing or duplicate column names")
        rows = list(reader)
        if any(None in row or any(value is None for value in row.values()) for row in rows):
            raise ValueError(f"{path}: malformed TSV row")
    return fields, rows


def _participants(path: Path | None) -> tuple[list[str], dict[str, dict[str, str]], dict]:
    if path is None:
        return [], {}, {}
    fields, rows = _read_tsv(path)
    if "participant_id" not in fields:
        raise ValueError(f"{path}: participant_id column is required")
    metadata: dict[str, dict[str, str]] = {}
    for row in rows:
        identifier = row["participant_id"].strip()
        if not identifier.startswith("sub-") or not LABEL.fullmatch(identifier[4:]):
            raise ValueError(f"{path}: invalid BIDS participant_id {identifier!r}")
        if identifier in metadata:
            raise ValueError(f"{path}: duplicate participant_id {identifier!r}")
        metadata[identifier] = {key: value or "n/a" for key, value in row.items() if key != "participant_id"}
    dictionary_path = path.with_suffix(".json")
    dictionary = {}
    if dictionary_path.exists():
        dictionary = json.loads(dictionary_path.read_text(encoding="utf-8"))
        if not isinstance(dictionary, dict):
            raise ValueError(f"{dictionary_path}: data dictionary must be a JSON object")
    return [field for field in fields if field != "participant_id"], metadata, dictionary


def _subject_directories(root: Path) -> list[tuple[str, str, Path]]:
    if not root.is_dir():
        raise ValueError(f"FreeSurfer directory not found: {root}")
    subjects = []
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.is_symlink():
            continue
        match = SUBJECT.fullmatch(directory.name)
        if not match:
            if (directory / "stats").is_dir():
                LOG.warning("Skipping non-BIDS FreeSurfer subject directory: %s", directory)
            continue
        participant = "sub-" + match.group(1)
        session = "ses-" + match.group(2) if match.group(2) else "n/a"
        if (directory / "stats").is_dir():
            subjects.append((participant, session, directory))
        if match.group(2) is None:
            for child in sorted(directory.iterdir()):
                session_match = SESSION.fullmatch(child.name)
                if session_match and child.is_dir() and not child.is_symlink() and (child / "stats").is_dir():
                    subjects.append((participant, child.name, child))
    seen: set[tuple[str, str]] = set()
    for participant, session, _ in subjects:
        key = participant, session
        if key in seen:
            raise ValueError(f"Multiple FreeSurfer directories for {participant}, {session}; no merging performed")
        seen.add(key)
    return subjects


def _bids_has_sessions(root: Path) -> bool:
    for subject in root.iterdir():
        match = SUBJECT.fullmatch(subject.name)
        if not match or match.group(2) is not None or not subject.is_dir():
            continue
        if any(SESSION.fullmatch(child.name) and child.is_dir() for child in subject.iterdir()):
            return True
    return False


def _stats(path: Path) -> tuple[list[tuple[str, str, dict]], bool, list[dict[str, str]]]:
    """Read FreeSurfer's declared ColHeaders and Measure records."""
    headers: list[str] | None = None
    units: dict[int, str] = {}
    measures: list[tuple[str, str, dict]] = []
    missing: list[dict[str, str]] = []
    data: list[list[str]] = []

    def number(value: str, column: str, context: str) -> str:
        result = _number(value, path, context)
        if result == "n/a":
            missing.append({"Column": column, "OriginalValue": value})
        return result

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# ColHeaders "):
            if headers is not None:
                raise ValueError(f"{path}: duplicate ColHeaders")
            headers = stripped[len("# ColHeaders "):].split()
            if len(headers) != len(set(headers)):
                raise ValueError(f"{path}: duplicate ColHeaders columns")
        elif stripped.startswith("# TableCol "):
            match = re.match(r"# TableCol\s+(\d+)\s+Units\s+(.+)$", stripped)
            if match:
                units[int(match.group(1)) - 1] = match.group(2).strip()
        elif stripped.startswith("# Measure "):
            fields = next(csv.reader([stripped[len("# Measure "):]], skipinitialspace=True))
            if len(fields) != 5:
                raise ValueError(f"{path}: malformed Measure record: {stripped}")
            category, name, description, value, unit = (field.strip() for field in fields)
            if not name:
                raise ValueError(f"{path}: empty Measure name")
            column = "__".join(("fs", _encoded(path.name), "measure", _encoded(name)))
            measures.append((column, number(value, column, name),
                             {"Description": description, "Units": unit,
                              "FreeSurferCategory": category, "FreeSurferMeasure": name}))
        elif not stripped.startswith("#"):
            data.append(stripped.split())
    supported = bool(measures)
    if data and headers:
        if "StructName" not in headers:
            return measures, False, missing
        supported = True
        index = headers.index("StructName")
        for row in data:
            if len(row) != len(headers):
                raise ValueError(f"{path}: expected {len(headers)} fields, found {len(row)}")
            region = row[index]
            for position, field in enumerate(headers):
                if field in {"StructName", "Index", "SegId"}:
                    continue
                column = "__".join(("fs", _encoded(path.name), "roi", _encoded(region), _encoded(field)))
                definition = {"Description": f"FreeSurfer {field} for {region}.",
                              "FreeSurferStructure": region, "FreeSurferField": field}
                if position in units and units[position] not in {"NA", "n/a", ""}:
                    definition["Units"] = units[position]
                measures.append((column, number(row[position], column, field), definition))
    elif data:
        return measures, False, missing
    return measures, supported, missing


def _json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run(bids_dir: Path, output_dir: Path, freesurfer_dir: Path, participants_file: Path | None,
        labels: list[str] | None, overwrite: bool) -> None:
    bids_dir, output_dir, freesurfer_dir = bids_dir.resolve(), output_dir.resolve(), freesurfer_dir.resolve()
    if not bids_dir.is_dir():
        raise ValueError(f"BIDS directory not found: {bids_dir}")
    if (bids_dir.is_relative_to(output_dir) or freesurfer_dir.is_relative_to(output_dir)
            or output_dir.is_relative_to(freesurfer_dir)):
        raise ValueError("Output directory must not contain an input or be inside the FreeSurfer input")
    if output_dir.is_relative_to(bids_dir) and not output_dir.is_relative_to(bids_dir / "derivatives"):
        raise ValueError("Output inside the BIDS input must be under derivatives/")
    if participants_file is None:
        candidate = bids_dir / "participants.tsv"
        participants_file = candidate if candidate.is_file() else None
    else:
        participants_file = participants_file.resolve()
        if not participants_file.is_file():
            raise ValueError(f"Participant table not found: {participants_file}")
    fields, metadata, dictionary = _participants(participants_file)
    selected = set()
    for value in labels or []:
        value = value.removeprefix("sub-")
        if not LABEL.fullmatch(value):
            raise ValueError(f"Invalid participant label: {value!r}")
        selected.add("sub-" + value)
    subjects = _subject_directories(freesurfer_dir)
    has_sessions = any(session != "n/a" for _, session, _ in subjects) or _bids_has_sessions(bids_dir)
    if has_sessions and "session" in fields:
        raise ValueError(f"{participants_file}: column 'session' conflicts with the output session column")
    if selected:
        found = {subject for subject, _, _ in subjects}
        missing = selected - found
        if missing:
            raise ValueError(f"No FreeSurfer stats directories for selected participants: {', '.join(sorted(missing))}")
        subjects = [item for item in subjects if item[0] in selected]
    if not subjects:
        raise ValueError(f"No BIDS-named FreeSurfer subject directories with stats found in {freesurfer_dir}")

    columns: dict[str, dict] = {}
    rows: list[dict[str, str]] = []
    unsupported: list[str] = []
    sources: list[str] = []
    missing_measurements: list[dict[str, str]] = []
    versions: dict[str, str] = {}
    missing_metadata = 0
    for participant, session, subject_dir in subjects:
        row = {"participant_id": participant}
        if has_sessions:
            row["session"] = session
        if participants_file and participant not in metadata:
            missing_metadata += 1
        row.update(metadata.get(participant, {}))
        build_stamp = subject_dir / "scripts" / "build-stamp.txt"
        if build_stamp.is_file():
            versions[str(build_stamp.relative_to(freesurfer_dir))] = build_stamp.read_text(encoding="utf-8").strip()
        tables = sorted((subject_dir / "stats").glob("*.stats"))
        if not tables:
            raise ValueError(f"No .stats files in {subject_dir / 'stats'}")
        count = 0
        for table in tables:
            if not table.is_file():
                continue
            relative = table.relative_to(freesurfer_dir).as_posix()
            extracted, supported, missing = _stats(table)
            if missing:
                LOG.warning("%s: converted %d NaN measurements to n/a; see provenance", relative, len(missing))
                missing_measurements.extend(
                    {"SourceFile": relative, **item} for item in missing
                )
            if not supported:
                unsupported.append(relative)
            if extracted:
                sources.append(relative)
            for name, value, definition in extracted:
                if name in fields:
                    raise ValueError(f"Participant metadata column conflicts with measure: {name}")
                if name in row:
                    raise ValueError(f"{table}: duplicate measure {name}")
                if name in columns and columns[name] != definition:
                    raise ValueError(f"{table}: inconsistent definition or units for {name}")
                columns[name] = definition
                row[name] = value
                count += 1
        if not count:
            raise ValueError(f"No supported scalar statistics for {participant}, {session} in {subject_dir}")
        rows.append(row)
    for path in unsupported:
        LOG.warning("Unsupported or partially supported statistics format: %s", path)
    if missing_metadata:
        LOG.warning("%d participant-session rows have no participant metadata match", missing_metadata)

    table_path = output_dir / "group" / "desc-volumix_summary.tsv"
    sidecar_path = table_path.with_suffix(".json")
    description_path = output_dir / "dataset_description.json"
    provenance_path = output_dir / "group" / "desc-volumix_provenance.json"
    targets = [table_path, sidecar_path, description_path, provenance_path]
    existing = [path for path in targets if path.exists()]
    if existing and not overwrite:
        raise ValueError(f"Output already exists: {existing[0]}; use --overwrite for Volumix outputs")
    if existing and not description_path.exists():
        raise ValueError(f"Refusing to overwrite files without a Volumix dataset description: {existing[0]}")
    if description_path.exists():
        existing_description = json.loads(description_path.read_text(encoding="utf-8"))
        if not isinstance(existing_description, dict) or not any(
            isinstance(item, dict) and item.get("Name") == "Volumix"
            for item in existing_description.get("GeneratedBy", [])
        ):
            raise ValueError(f"Refusing to overwrite another derivative dataset: {description_path}")
    output_dir.joinpath("group").mkdir(parents=True, exist_ok=True)
    with table_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["participant_id", *(["session"] if has_sessions else []),
                                                    *fields, *sorted(columns)],
                                delimiter="\t", lineterminator="\n", restval="n/a")
        writer.writeheader()
        writer.writerows(rows)
    sidecar = {"participant_id": {"Description": "BIDS participant identifier."}}
    if has_sessions:
        sidecar["session"] = {"Description": "BIDS session identifier; n/a when no session is encoded."}
    for field in fields:
        sidecar[field] = dictionary.get(field, {"Description": "Copied from participants.tsv; no source definition provided."})
    sidecar.update(columns)
    _json(sidecar_path, sidecar)
    _json(description_path, {"Name": "Volumix group statistics", "BIDSVersion": "1.10.1",
                             "DatasetType": "derivative", "GeneratedBy": [{"Name": "Volumix", "Version": VERSION}]})
    _json(provenance_path, {
        "Description": "Scalar statistics copied from FreeSurfer; no averaging or processing performed.",
        "FreeSurferDirectory": str(freesurfer_dir),
        "ParticipantsFile": str(participants_file) if participants_file else None,
        "ParticipantsDictionary": str(participants_file.with_suffix(".json")) if participants_file and participants_file.with_suffix(".json").is_file() else None,
        "SourceFilesRelativeToFreeSurferDirectory": sources,
        "UnsupportedFilesRelativeToFreeSurferDirectory": unsupported,
        "NaNMeasurements": missing_measurements,
        "ColumnNaming": "Double-underscore-separated FreeSurfer file, measure type, structure and field; single internal underscores are retained, other ambiguous characters are percent-encoded.",
        "SessionColumn": "Included if any BIDS subject has a session directory or any FreeSurfer subject has a session; absent source sessions are n/a." if has_sessions else "Omitted because no BIDS or FreeSurfer sessions were detected.",
        "MissingValue": "n/a; includes NaN values in FreeSurfer statistics, detailed in NaNMeasurements.",
        "ParticipantJoin": "Left join on participant_id; participant metadata repeated per session.",
        "RowsWithoutParticipantMetadata": missing_metadata,
        "FreeSurferBuildStamps": versions,
        "VersionNote": "Build stamps are recorded when present; inspect source processing provenance for missing versions.",
    })
    LOG.info("Wrote %d participant-session rows and %d measures to %s", len(rows), len(columns), table_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aggregate FreeSurfer scalar statistics into a group table.")
    parser.add_argument("bids_dir", type=Path, help="BIDS input root, optionally containing participants.tsv")
    parser.add_argument("output_dir", type=Path, help="Output derivative dataset root")
    parser.add_argument("analysis_level", choices=["group"])
    parser.add_argument("--freesurfer-dir", type=Path, help="FreeSurfer SUBJECTS_DIR (default: BIDS_DIR/derivatives/freesurfer)")
    parser.add_argument("--participants-file", type=Path, help="Explicit participants.tsv, overriding discovery")
    parser.add_argument("--participant-label", nargs="+", help="Select participant labels, with or without sub-")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing Volumix outputs")
    parser.add_argument("--version", action="version", version=f"volumix {VERSION}")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        run(args.bids_dir, args.output_dir, args.freesurfer_dir or args.bids_dir / "derivatives" / "freesurfer",
            args.participants_file, args.participant_label, args.overwrite)
    except (OSError, ValueError, csv.Error, json.JSONDecodeError) as exc:
        LOG.error("%s", exc)
        return 1
    return 0
