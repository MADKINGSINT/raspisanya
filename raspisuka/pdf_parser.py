from __future__ import annotations

import io
import re
from datetime import time

import pdfplumber

from raspisuka.models import ClassSchedule, LessonSlot, LessonVariant, ScheduleDocument, dedupe_variants


CLASS_RE = re.compile(r"^\s*(1[01]|[1-9])\s*([A-Za-zА-Яа-яЁё])\s*$")
TEACHER_RE = re.compile(
    r"^[А-ЯЁA-Z][а-яёa-z-]+(?:\s+[А-ЯЁA-Z]\.\s*[А-ЯЁA-Z]\.)$"
)
ROOM_RE = re.compile(
    r"(каб\.\s*[\w/-]+|спорт\.зал|малый спорт\.зал|большой спорт\.зал|актовый зал|бассейн|стадион)",
    re.IGNORECASE,
)
TIME_RANGE_RE = re.compile(r"(\d{2})[.:](\d{2})\s*-\s*(\d{2})[.:](\d{2})")


def parse_schedule_pdf(
    pdf_bytes: bytes,
    *,
    source_name: str,
    source_url: str | None,
    source_kind: str,
    schedule_date,
) -> ScheduleDocument:
    document = ScheduleDocument(
        source_name=source_name,
        source_url=source_url,
        source_kind=source_kind,
        schedule_date=schedule_date,
    )
    state = {
        "current_columns": [],
        "pending_slot": None,
    }

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables() or []:
                _parse_table_into_document(table, document, state)

    _flush_pending_slot(document, state)
    for class_schedule in document.classes.values():
        class_schedule.lessons.sort(key=lambda lesson: lesson.number)

    return document


def _parse_table_into_document(table: list[list[str | None]], document: ScheduleDocument, state: dict) -> None:
    current_columns = state["current_columns"]
    for raw_row in table:
        row = [normalize_cell(cell) for cell in raw_row]
        first = row[0] if len(row) > 0 else ""
        second = row[1] if len(row) > 1 else ""

        if first == "№" and second == "Время":
            _flush_pending_slot(document, state)
            current_columns.clear()
            for index in range(2, len(row), 2):
                class_name = normalize_class_name(row[index])
                if not class_name:
                    continue
                current_columns.append((class_name, ((1, index), (2, index + 1))))
            continue

        if first.isdigit() and second:
            _flush_pending_slot(document, state)
            time_range = parse_time_range(second)
            if time_range is None:
                continue

            state["pending_slot"] = {
                "number": int(first),
                "start": time_range[0],
                "end": time_range[1],
                "cells": {class_name: {} for class_name, _ in current_columns},
            }
            for class_name, subgroup_columns in current_columns:
                for subgroup, column_index in subgroup_columns:
                    if column_index >= len(row):
                        continue
                    cell_value = row[column_index]
                    if cell_value:
                        state["pending_slot"]["cells"][class_name][subgroup] = cell_value
            continue

        if state["pending_slot"] and not first and not second:
            for class_name, subgroup_columns in current_columns:
                for subgroup, column_index in subgroup_columns:
                    if column_index >= len(row):
                        continue
                    extra_text = row[column_index]
                    if not extra_text:
                        continue
                    current_value = state["pending_slot"]["cells"][class_name].get(subgroup, "")
                    state["pending_slot"]["cells"][class_name][subgroup] = (
                        f"{current_value}\n{extra_text}".strip() if current_value else extra_text
                    )

    state["current_columns"] = current_columns


def _flush_pending_slot(document: ScheduleDocument, state: dict) -> None:
    pending_slot = state.get("pending_slot")
    if not pending_slot:
        return

    for class_name, subgroup_texts in pending_slot["cells"].items():
        variants: list[LessonVariant] = []
        for subgroup, raw_text in subgroup_texts.items():
            if not raw_text.strip():
                continue
            variant = _parse_variant(raw_text, subgroup=subgroup)
            if variant:
                variants.append(variant)

        variants = dedupe_variants(variants)
        if not variants:
            continue

        class_schedule = document.classes.setdefault(class_name, ClassSchedule(class_name=class_name))
        class_schedule.lessons.append(
            LessonSlot(
                number=pending_slot["number"],
                start=pending_slot["start"],
                end=pending_slot["end"],
                variants=variants,
            )
        )

    state["pending_slot"] = None


def normalize_cell(value: str | None) -> str:
    if value is None:
        return ""
    value = value.replace("\xa0", " ")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{2,}", "\n", value)
    return value.strip()


def normalize_class_name(value: str | None) -> str | None:
    if not value:
        return None
    match = CLASS_RE.match(value.replace(" ", ""))
    if not match:
        return None
    return f"{int(match.group(1))}{match.group(2).upper()}"


def parse_time_range(value: str) -> tuple[time, time] | None:
    match = TIME_RANGE_RE.search(value.replace("\n", " "))
    if not match:
        return None
    return (
        time(hour=int(match.group(1)), minute=int(match.group(2))),
        time(hour=int(match.group(3)), minute=int(match.group(4))),
    )


def _parse_variant(raw_text: str, subgroup: int) -> LessonVariant | None:
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if not lines:
        return None

    teacher_parts: list[str] = []
    content_parts: list[str] = []
    for line in lines:
        if TEACHER_RE.match(line):
            teacher_parts.append(line)
        else:
            content_parts.append(line)

    teacher = ", ".join(teacher_parts) if teacher_parts else None
    combined_content = " ".join(content_parts).strip()
    if not combined_content:
        return None

    room_match = ROOM_RE.search(combined_content)
    room = room_match.group(1) if room_match else None
    subject = combined_content
    if room:
        subject = (combined_content[: room_match.start()] + combined_content[room_match.end() :]).strip()
    subject = re.sub(r"\s+", " ", subject).strip(" -")
    room = re.sub(r"\s+", " ", room).strip() if room else None

    if not subject:
        subject = combined_content

    return LessonVariant(
        subgroup=subgroup,
        subject=subject,
        room=room,
        teacher=teacher,
        raw_text=raw_text.strip(),
    )
