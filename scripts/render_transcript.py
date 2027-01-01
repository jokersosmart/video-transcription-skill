#!/usr/bin/env python3
"""Render common STT output formats into transcript.md and transcript.txt."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Segment:
    start: str | None
    end: str | None
    text: str
    speaker: str | None = None


TIMESTAMPED_LINE = re.compile(
    r"^\s*\[(?P<start>\d{1,2}:\d{2}(?::\d{2})?(?:[\.,]\d+)?)\s*(?:-|–|—|to|-->)\s*(?P<end>\d{1,2}:\d{2}(?::\d{2})?(?:[\.,]\d+)?)\]\s*(?P<text>.*)\s*$",
    flags=re.IGNORECASE,
)
CAPTION_LINE = re.compile(
    r"^\s*(?P<start>(?:\d{2,}:)?\d{2}:\d{2}[\.,]\d{1,3})\s*-->\s*"
    r"(?P<end>(?:\d{2,}:)?\d{2}:\d{2}[\.,]\d{1,3})(?:\s+.*)?$"
)
CLOCK_TIME = re.compile(r"\d+:\d{2}(?::\d{2})?(?:[.,]\d+)?")


def fail(message: str) -> "NoReturn":
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(2)


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(clean_text(item) for item in value).strip()
    return re.sub(r"\s+", " ", str(value)).strip()


def timestamp_seconds(value: Any) -> float:
    """Validate numeric seconds or a clock string without inventing a time."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("invalid timestamp")
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
        if ":" in value:
            if not CLOCK_TIME.fullmatch(value):
                raise ValueError("invalid clock timestamp")
            fields = value.split(":")
            seconds = float(fields[-1])
            if seconds >= 60 or (len(fields) == 3 and int(fields[-2]) >= 60):
                raise ValueError("clock timestamp component is out of range")
            value = seconds + int(fields[-2]) * 60
            if len(fields) == 3:
                value += int(fields[0]) * 3600
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("timestamp must be finite and non-negative")
    return seconds


def normalize_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    seconds = timestamp_seconds(value)
    if isinstance(value, (int, float)):
        # Round once at the precision rendered, then carry across minute/hour boundaries.
        total_tenths = round(seconds * 10)
        hours, rest = divmod(total_tenths, 36000)
        minutes, tenths = divmod(rest, 600)
        remainder = tenths / 10
        if hours:
            return f"{hours:02d}:{minutes:02d}:{remainder:04.1f}"
        return f"{minutes:02d}:{remainder:04.1f}"
    return value.replace(",", ".").strip()


def timing_pair(start: Any, end: Any, *, preserve: bool = False) -> tuple[str | None, str | None]:
    if start is None and end is None:
        return None, None
    if start is None or end is None:
        raise ValueError("incomplete timestamp interval")
    if timestamp_seconds(start) > timestamp_seconds(end):
        raise ValueError("timestamp interval ends before it starts")
    if preserve:
        return start, end
    return normalize_timestamp(start), normalize_timestamp(end)


def from_json_object(value: Any) -> list[Segment]:
    if isinstance(value, list):
        output: list[Segment] = []
        for item in value:
            output.extend(from_json_object(item))
        return output
    if isinstance(value, dict):
        # Prefer segment arrays and common response containers.
        for key in ("segments", "utterances", "results", "transcript"):
            if key in value and isinstance(value[key], (list, dict)):
                nested = from_json_object(value[key])
                if nested:
                    return nested
        text = value.get("text") or value.get("transcript") or value.get("content")
        if text is not None:
            start = value.get("start", value.get("start_time", value.get("startTime")))
            end = value.get("end", value.get("end_time", value.get("endTime")))
            speaker = value.get("speaker", value.get("speaker_label"))
            if not isinstance(text, str) and not (
                isinstance(text, list) and all(isinstance(item, str) for item in text)
            ):
                raise ValueError("JSON transcript text must be a string or a list of strings")
            body = clean_text(text)
            if body:
                start, end = timing_pair(start, end)
                return [Segment(start, end, body, clean_text(speaker) or None)]
            return []
    return []


def reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def parse_json_text(text: str) -> list[Segment]:
    # An invalid or empty structured STT response is not speech.
    return from_json_object(json.loads(text, parse_constant=reject_json_constant))


def parse_caption_blocks(text: str, *, webvtt: bool) -> list[Segment]:
    """Parse cue boundaries before examining payload lines."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = re.split(r"\n(?:[ \t]*\n)+", normalized) if normalized else []
    if webvtt and blocks:
        header = blocks[0].splitlines()[0]
        if not re.fullmatch(r"WEBVTT(?:[ \t].*)?", header):
            raise ValueError("missing WEBVTT header")
        if any(CAPTION_LINE.fullmatch(line.strip()) for line in blocks[0].splitlines()[1:]):
            raise ValueError("missing separator between WEBVTT header and first cue")
        blocks = blocks[1:]
    segments: list[Segment] = []
    for index, block in enumerate(blocks, 1):
        lines = block.splitlines()
        first = lines[0].strip()
        if webvtt and (
            re.fullmatch(r"NOTE(?:[ \t].*)?", first) or first in ("STYLE", "REGION")
        ):
            if any(CAPTION_LINE.fullmatch(line.strip()) for line in lines[1:]):
                raise ValueError(f"missing separator after WEBVTT metadata in block {index}")
            continue
        cue_index = 0 if CAPTION_LINE.fullmatch(first) else 1
        if cue_index == 1 and (not webvtt and not re.fullmatch(r"\d+", first)):
            raise ValueError(f"invalid caption cue identifier in block {index}")
        match = CAPTION_LINE.fullmatch(lines[cue_index].strip()) if len(lines) > cue_index else None
        if match is None:
            raise ValueError(f"invalid caption timing in block {index}")
        payload = lines[cue_index + 1:]
        if any(CAPTION_LINE.fullmatch(line.strip()) for line in payload):
            raise ValueError(f"missing caption block separator in block {index}")
        start, end = timing_pair(match.group("start"), match.group("end"), preserve=True)
        body = clean_text(" ".join(payload))
        if body:
            segments.append(Segment(start, end, body))
    return segments


def parse_plain_text(text: str) -> list[Segment]:
    lines = text.splitlines()
    if not any(TIMESTAMPED_LINE.fullmatch(line.strip()) for line in lines):
        # Retain compatibility with caption files saved with a .txt suffix.
        if any(CAPTION_LINE.fullmatch(line.strip()) for line in lines):
            webvtt = bool(lines and re.fullmatch(r"WEBVTT(?:[ \t].*)?", lines[0]))
            return parse_caption_blocks(text, webvtt=webvtt)
        body = clean_text(" ".join(line.strip() for line in lines if line.strip()))
        return [Segment(None, None, body)] if body else []
    segments: list[Segment] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        match = TIMESTAMPED_LINE.fullmatch(line)
        if match:
            start, end = timing_pair(match.group("start"), match.group("end"), preserve=True)
            body = clean_text(match.group("text"))
            if body:
                segments.append(Segment(start, end, body))
        else:
            # An untimed line is still part of the supplied transcript.
            segments.append(Segment(None, None, clean_text(line)))
    return segments


def parse_input(path: Path) -> list[Segment]:
    # Reject undecodable bytes before rendering; BOM is a file marker, not a spoken word.
    text = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".json":
        return parse_json_text(text)
    if suffix in (".srt", ".vtt"):
        return parse_caption_blocks(text, webvtt=suffix == ".vtt")
    return parse_plain_text(text)


def display_segment(segment: Segment) -> str:
    body = segment.text
    if segment.speaker:
        body = f"{segment.speaker}: {body}"
    if segment.start and segment.end:
        return f"[{segment.start}–{segment.end}] {body}"
    return body


def markdown_escape_metadata(value: str) -> str:
    return value.replace("\n", " ").strip()


def validate_destinations(destinations: list[Path], protected: list[Path]) -> None:
    """Refuse existing aliases before either output can be changed."""
    for path in destinations:
        if path.is_symlink():
            raise ValueError(f"output path is a symbolic link: {path}")
        if path.resolve() in protected:
            raise ValueError(f"output path aliases an input/source file: {path}")
        if path.exists():
            if not path.is_file():
                raise ValueError(f"output path is not a regular file: {path}")
            if any(original.exists() and path.samefile(original) for original in protected):
                raise ValueError(f"output path aliases an input/source file: {path}")
            if path.stat().st_nlink > 1:
                raise ValueError(f"output path is a hard-linked file: {path}")


def write_outputs(outputs: list[tuple[Path, str]]) -> None:
    # Stage both contents before replacing normal destination names. Replacing
    # a directory entry does not truncate an inode reachable through another name.
    staged: list[tuple[Path, Path]] = []
    try:
        for path, content in outputs:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix=".transcript-", delete=False
            ) as temporary:
                temp_path = Path(temporary.name)
                staged.append((temp_path, path))
                temporary.write(content)
        for temp_path, path in staged:
            os.replace(temp_path, path)
    finally:
        for temp_path, _ in staged:
            temp_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Render transcript files")
    parser.add_argument("input", help="Raw transcript file: TXT, SRT, VTT, or JSON")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--source-url", default="")
    parser.add_argument("--source-file", default="")
    parser.add_argument("--language", default="unknown")
    parser.add_argument("--title", default="Video Transcript")
    parser.add_argument("--note", default="Automatic speech recognition output; verify proper nouns and unclear words.")
    args = parser.parse_args()

    try:
        input_path = Path(args.input).expanduser().resolve()
        if not input_path.is_file():
            fail(f"transcript input does not exist: {input_path}")
        segments = parse_input(input_path)
    except (OSError, UnicodeError, ValueError, OverflowError, RuntimeError) as exc:
        fail(f"cannot parse transcript: {exc}")
    if not segments:
        fail("no transcript text was found in the input file")

    try:
        outdir = Path(args.output_dir).expanduser().resolve()
        destinations = [outdir / "transcript.md", outdir / "transcript.txt"]
        protected = [input_path]
        if args.source_file:
            protected.append(Path(args.source_file).expanduser().resolve())
        validate_destinations(destinations, protected)
        outdir.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, RuntimeError) as exc:
        fail(f"cannot prepare outputs: {exc}")
    source = args.source_url or args.source_file or str(input_path)
    timestamped = [display_segment(segment) for segment in segments]
    continuous = " ".join(segment.text for segment in segments)
    has_timestamps = any(segment.start and segment.end for segment in segments)
    timestamp_note = "來源有提供時間碼。" if has_timestamps else "時間碼：來源未提供。"
    if has_timestamps and not all(segment.start and segment.end for segment in segments):
        timestamp_note = "來源僅部分段落提供時間碼；其餘保留為無時間碼文字。"

    md = [
        f"# {markdown_escape_metadata(args.title)}",
        "",
        f"> 來源：{markdown_escape_metadata(source)}",
        f"> 語言：{markdown_escape_metadata(args.language)}；{timestamp_note}",
        f"> {markdown_escape_metadata(args.note)}",
        "",
        "## 含時間碼逐字稿" if has_timestamps else "## 逐字稿",
        "",
    ]
    for segment, line in zip(segments, timestamped):
        if segment.start and segment.end:
            prefix, body = line.split("] ", 1)
            md.append(f"**{prefix}]** {body}")
        else:
            md.append(line)
    md += ["", "## 連續全文", "", continuous, ""]
    try:
        write_outputs([
            (destinations[0], "\n".join(md)),
            (destinations[1], "\n".join(timestamped) + "\n"),
        ])
    except OSError as exc:
        fail(f"cannot write outputs: {exc}")
    print(outdir / "transcript.md")
    print(outdir / "transcript.txt")
    return 0


if __name__ == "__main__":
    main()
