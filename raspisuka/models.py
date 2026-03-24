from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
from typing import Iterable, List


@dataclass(slots=True)
class LessonVariant:
    subgroup: int | None
    subject: str
    room: str | None
    teacher: str | None
    raw_text: str


@dataclass(slots=True)
class LessonSlot:
    number: int
    start: time
    end: time
    variants: List[LessonVariant] = field(default_factory=list)

    def has_content(self) -> bool:
        return bool(self.variants)


@dataclass(slots=True)
class ClassSchedule:
    class_name: str
    lessons: List[LessonSlot] = field(default_factory=list)

    def next_after(self, lesson_number: int) -> LessonSlot | None:
        for lesson in self.lessons:
            if lesson.number > lesson_number and lesson.has_content():
                return lesson
        return None

    def upcoming(self, current_time: time) -> LessonSlot | None:
        for lesson in self.lessons:
            if lesson.start >= current_time and lesson.has_content():
                return lesson
        return None


@dataclass(slots=True)
class ScheduleDocument:
    source_name: str
    source_url: str | None
    source_kind: str
    schedule_date: date
    classes: dict[str, ClassSchedule] = field(default_factory=dict)

    def get_class(self, class_name: str) -> ClassSchedule | None:
        return self.classes.get(class_name)

    def available_classes(self) -> list[str]:
        return sorted(self.classes, key=sort_class_names)


@dataclass(slots=True)
class UserSettings:
    chat_id: int
    class_name: str
    subgroup: int | None
    notifications_enabled: bool


def sort_class_names(value: str) -> tuple[int, str]:
    digits = "".join(ch for ch in value if ch.isdigit())
    letters = "".join(ch for ch in value if ch.isalpha())
    return (int(digits or 0), letters)


def dedupe_variants(variants: Iterable[LessonVariant]) -> list[LessonVariant]:
    seen: set[tuple[int | None, str, str | None, str | None]] = set()
    result: list[LessonVariant] = []
    for variant in variants:
        key = (variant.subgroup, variant.subject, variant.room, variant.teacher)
        if key in seen:
            continue
        seen.add(key)
        result.append(variant)
    return result
