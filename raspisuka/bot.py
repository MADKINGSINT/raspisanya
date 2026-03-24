from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta

from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from raspisuka.config import Settings, load_settings
from raspisuka.models import LessonSlot
from raspisuka.pdf_parser import normalize_class_name
from raspisuka.schedule_service import ScheduleService
from raspisuka.site_client import SchoolSiteClient
from raspisuka.storage import Storage


LOGGER = logging.getLogger(__name__)
CLASS_INPUT_RE = re.compile(r"^\s*(1[01]|[1-9])\s*[A-Za-zА-Яа-яЁё]\s*$")


class RaspisukaBot:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.storage = Storage(settings.db_path)
        self.schedule_service = ScheduleService(
            site_client=SchoolSiteClient(settings.page_url, timeout=settings.request_timeout_seconds),
            default_schedule_path=settings.default_schedule_path,
        )
        self.notification_task: asyncio.Task | None = None
        self.notification_window = timedelta(seconds=settings.notification_window_seconds)
        self.effective_poll_interval_seconds = min(settings.poll_interval_seconds, 10)

    def build_application(self) -> Application:
        application = (
            Application.builder()
            .token(self.settings.telegram_bot_token)
            .post_init(self.post_init)
            .post_shutdown(self.post_shutdown)
            .build()
        )

        application.add_handler(CommandHandler("start", self.start))
        application.add_handler(CommandHandler("class", self.change_class))
        application.add_handler(CommandHandler("today", self.today))
        application.add_handler(CommandHandler("tomorrow", self.tomorrow))
        application.add_handler(CommandHandler("next", self.next_lesson))
        application.add_handler(CommandHandler("stop", self.stop_notifications))
        application.add_handler(CommandHandler("resume", self.resume_notifications))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))

        return application

    async def post_init(self, application: Application) -> None:
        self.notification_task = asyncio.create_task(self.notification_loop(application), name="raspisuka-notifier")

    async def post_shutdown(self, application: Application) -> None:
        if self.notification_task:
            self.notification_task.cancel()
            try:
                await self.notification_task
            except asyncio.CancelledError:
                pass

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        keyboard = await self._build_class_keyboard()
        text = (
            "Я РаспиСаня.\n\n"
            "Выбери класс кнопкой ниже или просто напиши его сообщением, например: <code>8А</code>.\n"
            "После этого я буду присылать уведомления после каждого урока с информацией о следующем занятии."
        )
        await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)

    async def change_class(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        keyboard = await self._build_class_keyboard()
        await update.effective_message.reply_text("Выбери новый класс или напиши его вручную.", reply_markup=keyboard)

    async def today(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = datetime.now(self.settings.timezone)
        await self._show_schedule_for_date(update, now.date(), "сегодня")

    async def tomorrow(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = datetime.now(self.settings.timezone)
        await self._show_schedule_for_date(update, now.date() + timedelta(days=1), "завтра")

    async def next_lesson(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = self.storage.get_user(update.effective_chat.id)
        if not user:
            await update.effective_message.reply_text("Сначала выбери класс через /start.")
            return

        now = datetime.now(self.settings.timezone)
        document = await asyncio.to_thread(self.schedule_service.get_schedule_for_class, now.date(), user.class_name)
        class_schedule = document.get_class(user.class_name) if document else None
        if not class_schedule:
            await update.effective_message.reply_text("На сегодня расписание для твоего класса не найдено.")
            return

        next_lesson = None
        for lesson in class_schedule.lessons:
            if lesson.start >= now.time() and lesson.variants:
                next_lesson = lesson
                break
        if not next_lesson:
            await update.effective_message.reply_text("На сегодня следующих уроков уже нет.")
            return

        await update.effective_message.reply_text(
            format_next_lesson_message(next_lesson, user.class_name),
            parse_mode="HTML",
            reply_markup=self._build_action_keyboard(),
        )

    async def stop_notifications(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        self.storage.set_notifications_enabled(update.effective_chat.id, False)
        await update.effective_message.reply_text("Уведомления выключены.")

    async def resume_notifications(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        self.storage.set_notifications_enabled(update.effective_chat.id, True)
        await update.effective_message.reply_text("Уведомления снова включены.")

    async def on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        text = (update.effective_message.text or "").strip()
        normalized_text = text.casefold()

        if normalized_text == "сегодня":
            await self.today(update, context)
            return

        if normalized_text == "завтра":
            await self.tomorrow(update, context)
            return

        if CLASS_INPUT_RE.match(text):
            class_name = normalize_class_name(text)
            await self._save_class(update.effective_chat.id, class_name)
            await update.effective_message.reply_text(
                f"Класс {class_name} сохранен. Уведомления включены.\n"
                "Можно сразу посмотреть расписание кнопками ниже или через /today и /tomorrow.",
                reply_markup=self._build_action_keyboard(),
            )
            return

        await update.effective_message.reply_text(
            "Не понял сообщение. Напиши класс вроде <code>9Б</code> или используй /start.",
            parse_mode="HTML",
        )

    async def notification_loop(self, application: Application) -> None:
        while True:
            try:
                await self.process_notifications(application)
            except Exception:
                LOGGER.exception("Ошибка фоновой отправки уведомлений")
            await asyncio.sleep(self.effective_poll_interval_seconds)

    async def process_notifications(self, application: Application) -> None:
        now = datetime.now(self.settings.timezone)
        users = self.storage.get_active_users()
        if not users:
            return

        schedule_cache: dict[str, tuple] = {}
        for user in users:
            cache_key = user.class_name
            if cache_key not in schedule_cache:
                document = await asyncio.to_thread(self.schedule_service.get_schedule_for_class, now.date(), user.class_name)
                schedule_cache[cache_key] = (document, document.get_class(user.class_name) if document else None)

            document, class_schedule = schedule_cache[cache_key]
            if not document or not class_schedule:
                continue

            for lesson in class_schedule.lessons:
                if not lesson.variants:
                    continue
                if self.storage.was_notification_sent(user.chat_id, now.date(), lesson.number):
                    continue
                if not should_send_notification(now, lesson, self.settings.timezone, self.notification_window):
                    continue

                next_lesson = None
                for candidate in class_schedule.lessons:
                    if candidate.number > lesson.number and candidate.variants:
                        next_lesson = candidate
                        break

                if next_lesson:
                    text = format_notification_message(lesson.number, next_lesson, user.class_name)
                else:
                    text = (
                        f"<b>{html.escape(user.class_name)}</b>\n"
                        f"Урок {lesson.number} закончился. На сегодня уроков больше нет."
                    )

                try:
                    await application.bot.send_message(chat_id=user.chat_id, text=text, parse_mode="HTML")
                    self.storage.mark_notification_sent(user.chat_id, now.date(), lesson.number)
                except Exception:
                    LOGGER.exception("Не удалось отправить уведомление в chat_id=%s", user.chat_id)

    async def _save_class(self, chat_id: int, class_name: str) -> None:
        self.storage.upsert_user(chat_id, class_name)

    async def _show_schedule_for_date(self, update: Update, target_date, human_label: str) -> None:
        user = self.storage.get_user(update.effective_chat.id)
        if not user:
            await update.effective_message.reply_text("Сначала выбери класс через /start.")
            return

        document = await asyncio.to_thread(self.schedule_service.get_schedule_for_class, target_date, user.class_name)
        class_schedule = document.get_class(user.class_name) if document else None
        if not class_schedule or not class_schedule.lessons:
            await update.effective_message.reply_text(
                f"На {human_label} расписание для твоего класса не найдено.",
                reply_markup=self._build_action_keyboard(),
            )
            return

        await update.effective_message.reply_text(
            format_schedule_message(user.class_name, human_label, target_date.strftime("%d.%m.%Y"), document.source_name, class_schedule.lessons),
            parse_mode="HTML",
            reply_markup=self._build_action_keyboard(),
        )

    async def _build_class_keyboard(self):
        today = datetime.now(self.settings.timezone).date()
        classes = await asyncio.to_thread(self.schedule_service.get_available_classes, today)
        if not classes:
            return ReplyKeyboardRemove()

        keyboard_rows = []
        row = []
        for class_name in classes:
            row.append(class_name)
            if len(row) == 4:
                keyboard_rows.append(row)
                row = []
        if row:
            keyboard_rows.append(row)

        return ReplyKeyboardMarkup(keyboard_rows, resize_keyboard=True, one_time_keyboard=False)

    def _build_action_keyboard(self) -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            [["Сегодня", "Завтра"], ["/next", "/class"], ["/stop", "/resume"]],
            resize_keyboard=True,
            one_time_keyboard=False,
        )


def format_schedule_message(
    class_name: str,
    human_label: str,
    date_label: str,
    source_name: str,
    lessons: list[LessonSlot],
) -> str:
    lines = [
        f"<b>{html.escape(class_name)}</b> — расписание на {html.escape(human_label)}",
        f"Дата: <b>{html.escape(date_label)}</b>",
        f"Источник: {html.escape(source_name)}",
        "",
    ]
    for lesson in lessons:
        lines.append(format_lesson_block(lesson))
    return "\n".join(lines)


def format_next_lesson_message(lesson: LessonSlot, class_name: str) -> str:
    return (
        f"<b>{html.escape(class_name)}</b>\n"
        f"Следующий урок:\n\n"
        f"{format_lesson_block(lesson)}"
    )


def format_notification_message(finished_lesson_number: int, next_lesson: LessonSlot, class_name: str) -> str:
    return (
        f"<b>{html.escape(class_name)}</b>\n"
        f"Урок {finished_lesson_number} закончился.\n"
        f"Дальше по расписанию:\n\n"
        f"{format_lesson_block(next_lesson)}"
    )


def format_lesson_block(lesson: LessonSlot) -> str:
    lines = [f"<b>{lesson.number}. {lesson.start.strftime('%H:%M')}-{lesson.end.strftime('%H:%M')}</b>"]
    variants = list(lesson.variants)
    show_subgroup = len(variants) > 1
    for variant in variants:
        prefix = f"{variant.subgroup} гр. " if show_subgroup and variant.subgroup else ""
        subject = html.escape(variant.subject)
        room = f" — <b>{html.escape(variant.room)}</b>" if variant.room else ""
        teacher = f" ({html.escape(variant.teacher)})" if variant.teacher else ""
        lines.append(f"• {prefix}{subject}{room}{teacher}")
    return "\n".join(lines)


def should_send_notification(now: datetime, lesson: LessonSlot, tzinfo, grace_period: timedelta) -> bool:
    lesson_end = datetime.combine(now.date(), lesson.end, tzinfo=tzinfo)
    return lesson_end <= now <= lesson_end + grace_period


def run_bot() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    bot = RaspisukaBot(settings)
    bot.build_application().run_polling()
