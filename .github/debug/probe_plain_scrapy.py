"""Temporary: what plain Scrapy (no browser, no impersonation, only a Firefox user
agent) gets from det_board_of_education's sources on a GitHub runner. Logs one
"PROBE" line per request and a summary. Debug only; don't merge it.

Run: scrapy runspider .github/debug/probe_plain_scrapy.py -s LOG_FILE=probe.log
"""

import json
import re
from collections import Counter
from datetime import date
from urllib.parse import urlencode

import scrapy

FIREFOX_UA = (
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
)
CALENDAR_URL = "https://www.detroitk12.org/about-dpscd/calendar"
BOARDDOCS_URL = "https://go.boarddocs.com/mi/detroit/Board.nsf"
COMMITTEE_IDS = [
    "A4EP6J588C05",  # Board of Education
    "AV3P665B8A5C",  # Academic
    "DQ9NPE60E27A",  # Committee of the Whole
    "ASYP7H633D29",  # Finance
    "BSKM5F5990B6",  # Oversight
    "ASYP7U6348D3",  # Policy
]
# The spider's range: two years back, one year ahead
MONTHS_BACK, MONTHS_AHEAD = 24, 12


def month_start(today, months):
    index = today.year * 12 + today.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


class ProbePlainScrapySpider(scrapy.Spider):
    name = "probe_plain_scrapy"
    custom_settings = {
        "USER_AGENT": FIREFOX_UA,
        "ROBOTSTXT_OBEY": False,
        "COOKIES_ENABLED": True,
        # One request at a time, 2 seconds apart, as the spider's BoardDocs calls
        "CONCURRENT_REQUESTS": 1,
        "DOWNLOAD_DELAY": 2,
        "AUTOTHROTTLE_ENABLED": False,
        "RETRY_ENABLED": False,
        "CLOSESPIDER_ERRORCOUNT": 0,
        "HTTPERROR_ALLOW_ALL": True,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.results = []
        self.lists = {}

    def start_requests(self):
        today = date.today()
        month = month_start(today, -1).isoformat()
        for label, url in [
            ("calendar page", CALENDAR_URL),
            ("calendar month", f"{CALENDAR_URL}?cal_date={month}"),
            ("boarddocs page", f"{BOARDDOCS_URL}/Public"),
        ]:
            yield self.request(label, url, priority=10)
        for committee_id in COMMITTEE_IDS:
            yield self.request(
                f"list {committee_id}",
                f"{BOARDDOCS_URL}/BD-GetMeetingsList",
                {"current_committee_id": committee_id},
                callback=self.parse_list,
                cb_kwargs={"committee_id": committee_id},
                priority=5,
            )

    def request(self, label, url, form=None, callback=None, **kwargs):
        options = dict(
            url=url,
            callback=callback or self.parse_page,
            errback=self.failed,
            dont_filter=True,
            meta={"label": label},
            **kwargs,
        )
        if form is None:
            return scrapy.Request(**options)
        return scrapy.Request(
            method="POST",
            body=urlencode(form),
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
            },
            **options,
        )

    def record(self, response, note=""):
        text = response.text if hasattr(response, "text") else ""
        if "Just a moment" in text or "cf-chl" in text:
            kind = "cloudflare challenge"
        elif "Request blocked" in text or "could not be satisfied" in text:
            kind = "cloudfront block"
        elif response.status == 200:
            kind = "ok"
        else:
            kind = "other"
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
        label = response.meta["label"]
        self.results.append((label, response.status, kind))
        self.logger.info(
            "PROBE %-30s %s %6d bytes  %-20s %s %s",
            label,
            response.status,
            len(response.body),
            kind,
            title.group(1).strip()[:40] if title else "",
            note,
        )
        return kind

    def parse_page(self, response):
        note = ""
        if response.meta["label"].startswith("calendar"):
            events = response.css("a.fsCalendarTitle[data-occur-id]")
            note = f"{len(events)} calendar events"
        self.record(response, note)

    def parse_list(self, response, committee_id):
        try:
            meetings = [m for m in json.loads(response.text) if m.get("unique")]
        except ValueError:
            meetings = None
        self.record(
            response, "unreadable" if meetings is None else f"{len(meetings)} meetings"
        )
        if not meetings:
            return
        today = date.today()
        first = month_start(today, -MONTHS_BACK).strftime("%Y%m%d")
        last = month_start(today, MONTHS_AHEAD + 1).strftime("%Y%m%d")
        for meeting in meetings:
            if first <= meeting.get("numberdate", "") < last:
                # A meeting in two committees keeps the first
                self.lists.setdefault(
                    meeting["unique"], (meeting["numberdate"], committee_id)
                )

    def failed(self, failure):
        label = failure.request.meta["label"]
        self.results.append((label, None, "no response"))
        self.logger.info("PROBE %-30s no response: %s", label, failure.value)

    def spider_idle_details(self):
        """Once the lists are in, request each meeting's details, newest first"""
        meetings = sorted(self.lists.items(), key=lambda m: m[1][0], reverse=True)
        for index, (meeting_id, (numberdate, committee_id)) in enumerate(meetings):
            yield self.request(
                f"details {numberdate} {meeting_id}",
                f"{BOARDDOCS_URL}/BD-GetMeeting",
                {"id": meeting_id, "current_committee_id": committee_id},
                callback=self.parse_details,
                # The scheduler takes the last added first otherwise
                priority=len(meetings) - index,
            )

    def parse_details(self, response):
        self.record(
            response, "" if "meeting-name" in response.text else "no meeting details"
        )

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.on_idle, signal=scrapy.signals.spider_idle)
        spider._details_queued = False
        return spider

    def on_idle(self, spider):
        if self._details_queued or not self.lists:
            return
        self._details_queued = True
        for request in self.spider_idle_details():
            self.crawler.engine.crawl(request)
        raise scrapy.exceptions.DontCloseSpider

    def closed(self, reason):
        kinds = Counter((label.split()[0], kind) for label, _, kind in self.results)
        self.logger.info("PROBE SUMMARY (%s)", reason)
        for (group, kind), count in sorted(kinds.items()):
            self.logger.info("PROBE SUMMARY %-10s %-20s %d", group, kind, count)
        first_block = next(
            (
                (index, label)
                for index, (label, _, kind) in enumerate(self.results)
                if kind in ("cloudfront block", "cloudflare challenge")
            ),
            None,
        )
        self.logger.info(
            "PROBE SUMMARY first block: %s",
            (
                f"request {first_block[0] + 1} ({first_block[1]})"
                if first_block
                else "none"
            ),
        )
