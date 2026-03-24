from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup


CLASS_GROUPS = {
    "14": {1, 4},
    "2367": {2, 3, 6, 7},
    "58-11": {5, 8, 9, 10, 11},
}

WEEKDAY_SLUGS = {
    0: "ponedelnik",
    1: "vtornik",
    2: "sreda",
    3: "chetverg",
    4: "pyatnitsa",
    5: "subbota",
    6: "voskresene",
}


@dataclass(slots=True)
class PdfLink:
    title: str
    href: str
    absolute_url: str


class SchoolSiteClient:
    def __init__(self, page_url: str, timeout: int = 30) -> None:
        self.page_url = page_url
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/123.0.0.0 Safari/537.36"
                )
            }
        )

    def fetch_page_links(self) -> list[PdfLink]:
        response = self.session.get(self.page_url, timeout=self.timeout)
        response.raise_for_status()
        response.encoding = response.encoding or "utf-8"
        soup = BeautifulSoup(response.text, "html.parser")
        links: list[PdfLink] = []
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"].strip()
            if ".pdf" not in href.lower():
                continue
            title = self._normalize_text(anchor.get_text(" ", strip=True))
            links.append(
                PdfLink(
                    title=title,
                    href=href,
                    absolute_url=urljoin(self.page_url, href),
                )
            )
        return links

    def download_pdf(self, url: str) -> bytes:
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        return response.content

    def find_daily_link(self, links: Iterable[PdfLink], target_date: date, class_number: int) -> PdfLink | None:
        group_key = resolve_group_key(class_number)
        date_str = target_date.strftime("%d.%m.%Y")

        for link in links:
            haystack = f"{link.title} {link.href}".lower().replace("\xa0", " ")
            if group_key not in haystack:
                continue
            if date_str.lower() not in haystack:
                continue
            return link
        return None

    def find_weekly_link(self, links: Iterable[PdfLink], target_date: date, class_number: int) -> PdfLink | None:
        group_key = resolve_group_key(class_number)
        weekday_slug = WEEKDAY_SLUGS[target_date.weekday()]

        for link in links:
            haystack = f"{link.title} {link.href}".lower()
            if group_key not in haystack:
                continue
            if weekday_slug not in haystack:
                continue
            if "_na_" in haystack:
                continue
            return link
        return None

    @staticmethod
    def _normalize_text(text: str) -> str:
        return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def resolve_group_key(class_number: int) -> str:
    for group_key, numbers in CLASS_GROUPS.items():
        if class_number in numbers:
            return group_key
    raise ValueError(f"Для класса {class_number} не найдена группа PDF")
