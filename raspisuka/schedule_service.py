from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from raspisuka.config import WEEKDAY_KEYS
from raspisuka.models import ClassSchedule, LessonSlot, LessonVariant, ScheduleDocument, sort_class_names
from raspisuka.pdf_parser import normalize_class_name, parse_schedule_pdf
from raspisuka.site_client import SchoolSiteClient


CLASS_NUMBER_RE = re.compile(r"^(1[01]|[1-9])")


class ScheduleService:
    def __init__(self, site_client: SchoolSiteClient, default_schedule_path: Path) -> None:
        self.site_client = site_client
        self.default_schedule_path = default_schedule_path
        self._cache: dict[tuple[date, str], tuple[datetime, ScheduleDocument]] = {}

    def get_schedule_for_class(self, target_date: date, class_name: str) -> ScheduleDocument | None:
        normalized = normalize_class_name(class_name)
        if not normalized:
            return None

        class_number = extract_class_number(normalized)
        cache_key = (target_date, f"class:{class_number}")
        cached = self._cache.get(cache_key)
        if cached and cached[0] > datetime.utcnow():
            return cached[1]

        links = self.site_client.fetch_page_links()

        daily_link = self.site_client.find_daily_link(links, target_date, class_number)
        if daily_link:
            document = parse_schedule_pdf(
                self.site_client.download_pdf(daily_link.absolute_url),
                source_name=daily_link.title or "Ежедневный PDF",
                source_url=daily_link.absolute_url,
                source_kind="daily_pdf",
                schedule_date=target_date,
            )
            self._cache[cache_key] = (datetime.utcnow() + timedelta(minutes=10), document)
            return document

        local_default = self._load_local_default_schedule(target_date)
        if local_default and normalized in local_default.classes:
            self._cache[cache_key] = (datetime.utcnow() + timedelta(minutes=10), local_default)
            return local_default

        weekly_link = self.site_client.find_weekly_link(links, target_date, class_number)
        if weekly_link:
            document = parse_schedule_pdf(
                self.site_client.download_pdf(weekly_link.absolute_url),
                source_name=weekly_link.title or "Базовый недельный PDF",
                source_url=weekly_link.absolute_url,
                source_kind="weekly_pdf",
                schedule_date=target_date,
            )
            self._cache[cache_key] = (datetime.utcnow() + timedelta(minutes=30), document)
            return document

        return local_default

    def get_available_classes(self, target_date: date) -> list[str]:
        classes: set[str] = set()
        for probe in ("5А", "2А", "1А"):
            document = self.get_schedule_for_class(target_date, probe)
            if document:
                classes.update(document.available_classes())
        local_default = self._load_local_default_schedule(target_date)
        if local_default:
            classes.update(local_default.available_classes())
        return sorted(classes, key=sort_class_names)

    def _load_local_default_schedule(self, target_date: date) -> ScheduleDocument | None:
        if not self.default_schedule_path.exists():
            return None

        data = json.loads(self.default_schedule_path.read_text(encoding="utf-8"))
        classes_payload = data.get("classes", {})
        weekday_key = WEEKDAY_KEYS[target_date.weekday()]

        document = ScheduleDocument(
            source_name="Локальный default_schedule.json",
            source_url=str(self.default_schedule_path),
            source_kind="local_default",
            schedule_date=target_date,
        )

        for raw_class_name, payload in classes_payload.items():
            class_name = normalize_class_name(raw_class_name)
            if not class_name:
                continue

            lessons_payload = payload.get(weekday_key) or payload.get(target_date.strftime("%d.%m.%Y")) or []
            lessons: list[LessonSlot] = []
            for item in lessons_payload:
                variants: list[LessonVariant] = []
                for variant in item.get("variants", []):
                    variants.append(
                        LessonVariant(
                            subgroup=variant.get("subgroup"),
                            subject=variant["subject"],
                            room=variant.get("room"),
                            teacher=variant.get("teacher"),
                            raw_text=variant["subject"],
                        )
                    )
                if not variants:
                    continue
                start = datetime.strptime(item["start"], "%H:%M").time()
                end = datetime.strptime(item["end"], "%H:%M").time()
                lessons.append(
                    LessonSlot(
                        number=int(item["number"]),
                        start=start,
                        end=end,
                        variants=variants,
                    )
                )
            if lessons:
                document.classes[class_name] = ClassSchedule(class_name=class_name, lessons=lessons)

        return document if document.classes else None


def extract_class_number(class_name: str) -> int:
    match = CLASS_NUMBER_RE.match(class_name)
    if not match:
        raise ValueError(f"Не удалось определить номер класса: {class_name}")
    return int(match.group(1))
