# import re
# from collections import defaultdict
# from datetime import datetime
# from urllib.parse import urlencode
# from zoneinfo import ZoneInfo

# from city_scrapers_core.constants import BOARD, COMMITTEE, FORUM
# from city_scrapers_core.items import Meeting
# from city_scrapers_core.spiders import CityScrapersSpider
# from dateutil.relativedelta import relativedelta
# from scrapy import Request
# from scrapy.spidermiddlewares.httperror import HttpError
# from w3lib.html import remove_tags, replace_entities


# class DetBoardOfEducationSpider(CityScrapersSpider):
#     name = "det_board_of_education"
#     agency = "Detroit Public Schools Community District"
#     timezone = "America/Detroit"

#     base_url = "https://www.detroitk12.org"
#     calendar_url = base_url + "/about-dpscd/calendar"
#     # The calendar on the page above loads each month and each event's details
#     # from this element
#     element_url = base_url + "/fs/elements/87542"
#     element_params = {
#         "is_draft": "false",
#         "is_load_more": "true",
#         "page_id": "648",
#         "parent_id": "87542",
#     }

#     # Agendas and their attachments are posted on BoardDocs. Its meetings lists
#     # are loaded before the calendar, so each calendar meeting can be matched to
#     # its agenda as it's parsed.
#     # BoardDocs sits behind CloudFront, which limits requests per IP. The spider
#     # only makes one request per committee, well under the limit, so a failed
#     # list is skipped instead of retried: its meetings just have no agenda link.
#     boarddocs_url = "https://go.boarddocs.com/mi/detroit/Board.nsf"
#     # Committees from BoardDocs' Board/Committee menu that the calendar has
#     # meetings for. Oversight (BSKM5F5990B6) has had none since 2021.
#     boarddocs_committee_ids = [
#         "A4EP6J588C05",  # Board of Education
#         "AV3P665B8A5C",  # Academic
#         "DQ9NPE60E27A",  # Committee of the Whole
#         "ASYP7H633D29",  # Finance
#         "ASYP7U6348D3",  # Policy
#     ]
#     # Title words that don't tell meetings on the same day apart
#     title_stop_words = {"dpscd", "board", "committee", "meeting", "the", "of", "and"}

#     # Months before and after the current one to scrape
#     months_back = 12
#     months_ahead = 2

#     custom_settings = {
#         "ROBOTSTXT_OBEY": False,
#         # Plain Scrapy with a Firefox User-Agent. Cloudflare (the calendar) and
#         # CloudFront (BoardDocs) both let it through.
#         "USER_AGENT": (
#             "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) "
#             "Gecko/20100101 Firefox/140.0"
#         ),
#         "DOWNLOAD_DELAY": 5,
#     }

#     request_headers = {"X-Requested-With": "XMLHttpRequest"}
#     boarddocs_headers = {
#         "Content-Type": "application/x-www-form-urlencoded",
#         "X-Requested-With": "XMLHttpRequest",
#     }

#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         # -a arguments arrive as strings
#         self.months_back = int(self.months_back)
#         self.months_ahead = int(self.months_ahead)
#         # BoardDocs meetings by date, as {"20261110": {id: name, ...}}. Keyed by
#         # id, since a meeting can be in more than one committee's list.
#         self.boarddocs_meetings = defaultdict(dict)

#     # The calendar also has school events (holidays, fairs, games), so only events
#     # naming the board or a committee are kept
#     meeting_re = re.compile(r"\b(board|committee)\b", re.I)
#     # Start of a street address, like "3011 W. Grand Blvd." but not "12th Floor"
#     street_number_re = re.compile(r"\b(\d+)\s+[A-Za-z]")
#     # Venues that are sometimes listed without their address
#     known_addresses = {
#         "fisher building": "3011 W. Grand Blvd. Detroit, MI 48202",
#     }

#     def start_requests(self):
#         """The calendar is the source of the meetings. BoardDocs' meetings lists
#         (5 quick requests) are loaded first, only to add each meeting's agenda
#         link as it's parsed; the calendar requests follow once they're in."""
#         yield from self._request_boarddocs_list()

#     def _calendar_requests(self):
#         # The current month in Detroit, not on the machine running the crawl
#         this_month = datetime.now(tz=ZoneInfo(self.timezone)).replace(day=1)
#         for offset in range(-self.months_back, self.months_ahead + 1):
#             cal_date = (this_month + relativedelta(months=offset)).strftime("%Y-%m-%d")
#             yield Request(
#                 self._element_url(cal_date=cal_date),
#                 headers=self.request_headers,
#                 callback=self.parse,
#                 errback=self.log_failure,
#                 cb_kwargs={"source": f"{self.calendar_url}?cal_date={cal_date}"},
#             )

#     def log_failure(self, failure):
#         """Debug: log each failed request, and whether Cloudflare blocked it"""
#         if failure.check(HttpError):
#             response = failure.value.response
#             title = response.css("title::text").get(default="").strip()
#             self.logger.warning(
#                 "Blocked %s: status=%s cf-mitigated=%s server=%s title=%r",
#                 response.url,
#                 response.status,
#                 response.headers.get("cf-mitigated", b"").decode(),
#                 response.headers.get("server", b"").decode(),
#                 title,
#             )
#         else:
#             self.logger.warning("Failed %s: %r", failure.request.url, failure.value)

#     def parse(self, response, source=None):
#         """Request the details of each board meeting in a month of the calendar"""
#         if not response.css(".fsCalendar"):
#             # A month without meetings still has the calendar grid, so this means
#             # the page itself changed, or a challenge page came back as a 200
#             title = response.css("title::text").get(default="").strip()
#             self.logger.warning(
#                 "No calendar found at %s (status=%s title=%r)",
#                 response.url,
#                 response.status,
#                 title,
#             )
#             return
#         events = response.css("a.fsCalendarTitle[data-occur-id]")
#         meetings = [
#             event
#             for event in events
#             if self.meeting_re.search(self._clean(event.attrib.get("title", "")))
#         ]
#         self.logger.info(
#             "Calendar %s: %d events, %d board meetings",
#             source,
#             len(events),
#             len(meetings),
#         )
#         # All-day events (holidays, PD days) use a different class and are skipped
#         for event in meetings:
#             yield Request(
#                 self._element_url(
#                     occur_id=event.attrib["data-occur-id"], show_event="true"
#                 ),
#                 headers=self.request_headers,
#                 callback=self.parse_detail,
#                 errback=self.log_failure,
#                 cb_kwargs={"source": source or self.calendar_url},
#             )

#     def parse_detail(self, response, source=None):
#         """Parse a meeting from an event's details"""
#         title = self._clean(" ".join(response.css(".fsTitle ::text").getall()))
#         start = self._parse_time(response, "fsStartTime")
#         if not title or not start:
#             self.logger.warning("No meeting title or start found at %s", response.url)
#             return
#         description = self._parse_description(response)
#         meeting = Meeting(
#             title=title,
#             description=description,
#             classification=self._parse_classification(title),
#             start=start,
#             end=self._parse_time(response, "fsEndTime"),
#             all_day=False,
#             time_notes="",
#             location=self._parse_location(response, description),
#             links=self._boarddocs_links(title, start),
#             source=source or self.calendar_url,
#         )
#         meeting["status"] = self._get_status(meeting, text=description)
#         meeting["id"] = self._get_id(meeting)
#         yield meeting

#     def _element_url(self, **params):
#         return f"{self.element_url}?{urlencode({**params, **self.element_params})}"

#     @staticmethod
#     def _clean(text):
#         return re.sub(r"\s+", " ", text).strip()

#     def _parse_description(self, response):
#         """All text of the event's description, keeping its line breaks.
#         Links keep their text, so "Join by Computer: <a>https://...</a>" stays on
#         one line."""
#         html = response.css(".fsDescription").get() or ""
#         # Line breaks, paragraphs, divs and list items each start a new line
#         html = re.sub(
#             r"<br\s*/?>|</?(?:div|p|li|ul|ol|h\d)\b[^>]*>", "\n", html, flags=re.I
#         )
#         text = replace_entities(remove_tags(html))
#         lines = [self._clean(line) for line in text.split("\n")]
#         return "\n".join(line for line in lines if line)

#     def _parse_classification(self, title):
#         title = title.lower()
#         if "committee" in title:
#             return COMMITTEE
#         if "hearing" in title or "community meeting" in title:
#             return FORUM
#         return BOARD

#     def _parse_time(self, response, css_class):
#         """Naive Detroit datetime from a time element like
#         <time datetime="2026-11-10T17:00:00-05:00">. A time in another offset,
#         like UTC, is converted to Detroit time first."""
#         value = response.css(f".fsEventDetails time.{css_class}::attr(datetime)").get()
#         if not value:
#             return None
#         try:
#             parsed = datetime.fromisoformat(value)
#         except ValueError:
#             self.logger.warning(
#                 "Unparseable %s %r at %s", css_class, value, response.url
#             )
#             return None
#         if parsed.tzinfo:
#             parsed = parsed.astimezone(ZoneInfo(self.timezone))
#         return parsed.replace(tzinfo=None)

#     def _parse_location(self, response, description):
#         text = self._clean(" ".join(response.css(".fsLocation ::text").getall()))
#         if not text:
#             # Some events only list the location in the description, as
#             # "Location: ..." and "Address: ..." lines
#             name = re.search(r"^Location:\s*(.+)$", description, re.M)
#             address = re.search(r"^Address:\s*(.+)$", description, re.M)
#             return {
#                 "name": name.group(1) if name else "TBD",
#                 "address": address.group(1) if address else "",
#             }
#         # Add missing spaces, like in "Grand Blvd.Detroit"
#         text = re.sub(r"\.(?=[A-Z])", ". ", text)

#         street_number = self.street_number_re.search(text)
#         if not street_number:
#             # A venue without its address, like "Fisher Building, 12th Floor"
#             address = next(
#                 (
#                     address
#                     for venue, address in self.known_addresses.items()
#                     if venue in text.lower()
#                 ),
#                 "",
#             )
#             return {"name": text, "address": address}

#         name = text[: street_number.start()].strip(" ,")
#         address = text[street_number.start() :]
#         if not name:
#             # The venue name is often only in the description, as
#             # "In-Person Meeting: Mumford High School 17525 Wyoming St ..."
#             name_match = re.search(
#                 r"In-Person Meeting:\s*(.+?),?\s+" + street_number.group(1) + r"\b",
#                 description,
#             )
#             if name_match:
#                 name = name_match.group(1)
#         return {"name": name, "address": address}

#     # BoardDocs: agenda links only

#     def _request_boarddocs_list(self, index=0):
#         """Request one committee's meetings list at a time, then the calendar once
#         the last list is in"""
#         if index >= len(self.boarddocs_committee_ids):
#             self.logger.info(
#                 "BoardDocs meetings loaded for %d dates", len(self.boarddocs_meetings)
#             )
#             yield from self._calendar_requests()
#             return
#         yield Request(
#             f"{self.boarddocs_url}/BD-GetMeetingsList?open",
#             method="POST",
#             body=f"current_committee_id={self.boarddocs_committee_ids[index]}",
#             headers=self.boarddocs_headers,
#             callback=self._parse_boarddocs_list,
#             errback=self._boarddocs_list_failed,
#             cb_kwargs={"index": index},
#             dont_filter=True,
#         )

#     def _parse_boarddocs_list(self, response, index):
#         """Store the meetings of one committee's list, then request the next"""
#         try:
#             meetings = response.json()
#         except ValueError:
#             self.logger.warning(
#                 "Unreadable BoardDocs meetings for committee %s",
#                 self.boarddocs_committee_ids[index],
#             )
#             meetings = []
#         # The list ends with an empty object
#         for meeting in meetings:
#             if (
#                 isinstance(meeting, dict)
#                 and meeting.get("numberdate")
#                 and meeting.get("unique")
#             ):
#                 self.boarddocs_meetings[meeting["numberdate"]][meeting["unique"]] = (
#                     meeting.get("name", "")
#                 )
#         yield from self._request_boarddocs_list(index=index + 1)

#     def _boarddocs_list_failed(self, failure):
#         """Skip a committee whose list failed, so its meetings have no agenda
#         link, and go on to the next"""
#         index = failure.request.cb_kwargs["index"]
#         self.logger.warning(
#             "BoardDocs meetings for committee %s failed: %r",
#             self.boarddocs_committee_ids[index],
#             failure.value,
#         )
#         yield from self._request_boarddocs_list(index=index + 1)

#     def _boarddocs_links(self, title, start):
#         """Link to the meeting's BoardDocs agenda, which has its attachments.

#         BoardDocs titles differ from the calendar's ("Regular Board Meeting" vs
#         "DPSCD Regular Board Meeting"), so meetings are matched by date, and by the
#         title words they share when there's more than one meeting that day.
#         """
#         words = self._title_words(title)
#         scored = []
#         for boarddocs_id, name in self.boarddocs_meetings.get(
#             start.strftime("%Y%m%d"), {}
#         ).items():
#             name_words = self._title_words(name)
#             shared = len(words & name_words)
#             if shared:
#                 scored.append((shared / len(words | name_words), boarddocs_id))
#         if not scored:
#             return []
#         scored.sort(reverse=True)
#         if len(scored) > 1 and scored[0][0] == scored[1][0]:
#             self.logger.warning(
#                 "Several BoardDocs agendas match %s on %s", title, start.date()
#             )
#             return []
#         return [
#             {
#                 "title": "Agenda",
#                 "href": f"{self.boarddocs_url}/goto?open&id={scored[0][1]}",
#             }
#         ]

#     def _title_words(self, title):
#         """Distinguishing words of a title, without plurals ("Academics")"""
#         words = {
#             re.sub(r"s$", "", word) for word in re.findall(r"[a-z]+", title.lower())
#         }
#         return words - self.title_stop_words
import re
from collections import defaultdict
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from city_scrapers_core.constants import BOARD, COMMITTEE, FORUM
from city_scrapers_core.items import Meeting
from city_scrapers_core.spiders import CityScrapersSpider
from dateutil.relativedelta import relativedelta
from scrapy import Request
from scrapy.spidermiddlewares.httperror import HttpError
from w3lib.html import remove_tags, replace_entities


class DetBoardOfEducationSpider(CityScrapersSpider):
    name = "det_board_of_education"
    agency = "Detroit Public Schools Community District"
    timezone = "America/Detroit"

    base_url = "https://www.detroitk12.org"
    calendar_url = base_url + "/about-dpscd/calendar"
    # The calendar on the page above loads each month and each event's details
    # from this element
    element_url = base_url + "/fs/elements/87542"
    element_params = {
        "is_draft": "false",
        "is_load_more": "true",
        "page_id": "648",
        "parent_id": "87542",
    }

    # Agendas and their attachments are posted on BoardDocs. Its meetings lists
    # are loaded before the calendar, so each calendar meeting can be matched to
    # its agenda as it's parsed.
    # BoardDocs sits behind CloudFront, which limits requests per IP. The spider
    # only makes one request per committee, well under the limit, so a failed
    # list is skipped instead of retried: its meetings just have no agenda link.
    boarddocs_url = "https://go.boarddocs.com/mi/detroit/Board.nsf"
    # Committees from BoardDocs' Board/Committee menu that the calendar has
    # meetings for. Oversight (BSKM5F5990B6) has had none since 2021.
    boarddocs_committee_ids = [
        "A4EP6J588C05",  # Board of Education
        "AV3P665B8A5C",  # Academic
        "DQ9NPE60E27A",  # Committee of the Whole
        "ASYP7H633D29",  # Finance
        "ASYP7U6348D3",  # Policy
    ]
    # Title words that don't tell meetings on the same day apart
    title_stop_words = {"dpscd", "board", "committee", "meeting", "the", "of", "and"}

    # Months before and after the current one to scrape
    months_back = 12
    months_ahead = 2

    custom_settings = {
        "ROBOTSTXT_OBEY": False,
        # Plain Scrapy with a Firefox User-Agent. Cloudflare (the calendar) and
        # CloudFront (BoardDocs) both let it through.
        "USER_AGENT": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) "
            "Gecko/20100101 Firefox/140.0"
        ),
        "DOWNLOAD_DELAY": 5,
    }

    request_headers = {"X-Requested-With": "XMLHttpRequest"}
    boarddocs_headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Requested-With": "XMLHttpRequest",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # -a arguments arrive as strings
        self.months_back = int(self.months_back)
        self.months_ahead = int(self.months_ahead)
        # BoardDocs meetings by date, as {"20261110": {id: name, ...}}. Keyed by
        # id, since a meeting can be in more than one committee's list.
        self.boarddocs_meetings = defaultdict(dict)

    # The calendar also has school events (holidays, fairs, games), so only events
    # naming the board or a committee are kept
    meeting_re = re.compile(r"\b(board|committee)\b", re.I)
    # Start of a street address, like "3011 W. Grand Blvd." but not "12th Floor"
    street_number_re = re.compile(r"\b(\d+)\s+[A-Za-z]")
    # Venues that are sometimes listed without their address
    known_addresses = {
        "fisher building": "3011 W. Grand Blvd. Detroit, MI 48202",
    }

    def start_requests(self):
        """The calendar is the source of the meetings. BoardDocs' meetings lists
        (5 quick requests) are loaded first, only to add each meeting's agenda
        link as it's parsed; the calendar requests follow once they're in."""
        yield from self._request_boarddocs_list()

    def _calendar_requests(self):
        # The current month in Detroit, not on the machine running the crawl
        this_month = datetime.now(tz=ZoneInfo(self.timezone)).replace(day=1)
        for offset in range(-self.months_back, self.months_ahead + 1):
            cal_date = (this_month + relativedelta(months=offset)).strftime("%Y-%m-%d")
            yield Request(
                self._element_url(cal_date=cal_date),
                headers=self.request_headers,
                callback=self.parse,
                errback=self.log_failure,
                cb_kwargs={"source": f"{self.calendar_url}?cal_date={cal_date}"},
            )

    def log_failure(self, failure):
        """Debug: log each failed request, and whether Cloudflare blocked it"""
        if failure.check(HttpError):
            response = failure.value.response
            title = response.css("title::text").get(default="").strip()
            self.logger.warning(
                "Blocked %s: status=%s cf-mitigated=%s server=%s title=%r",
                response.url,
                response.status,
                response.headers.get("cf-mitigated", b"").decode(),
                response.headers.get("server", b"").decode(),
                title,
            )
        else:
            self.logger.warning("Failed %s: %r", failure.request.url, failure.value)

    def parse(self, response, source=None):
        """Request the details of each board meeting in a month of the calendar"""
        if not response.css(".fsCalendar"):
            # A month without meetings still has the calendar grid, so this means
            # the page itself changed, or a challenge page came back as a 200
            title = response.css("title::text").get(default="").strip()
            self.logger.warning(
                "No calendar found at %s (status=%s title=%r)",
                response.url,
                response.status,
                title,
            )
            return
        events = response.css("a.fsCalendarTitle[data-occur-id]")
        meetings = [
            event
            for event in events
            if self.meeting_re.search(self._clean(event.attrib.get("title", "")))
        ]
        self.logger.info(
            "Calendar %s: %d events, %d board meetings",
            source,
            len(events),
            len(meetings),
        )
        # All-day events (holidays, PD days) use a different class and are skipped
        for event in meetings:
            yield Request(
                self._element_url(
                    occur_id=event.attrib["data-occur-id"], show_event="true"
                ),
                headers=self.request_headers,
                callback=self.parse_detail,
                errback=self.log_failure,
                cb_kwargs={"source": source or self.calendar_url},
            )

    def parse_detail(self, response, source=None):
        """Parse a meeting from an event's details"""
        title = self._clean(" ".join(response.css(".fsTitle ::text").getall()))
        start = self._parse_time(response, "fsStartTime")
        if not title or not start:
            self.logger.warning("No meeting title or start found at %s", response.url)
            return
        description = self._parse_description(response)
        meeting = Meeting(
            title=title,
            description=description,
            classification=self._parse_classification(title),
            start=start,
            end=self._parse_time(response, "fsEndTime"),
            all_day=False,
            time_notes="",
            location=self._parse_location(response, description),
            links=self._boarddocs_links(title, start),
            source=source or self.calendar_url,
        )
        meeting["status"] = self._get_status(meeting, text=description)
        meeting["id"] = self._get_id(meeting)
        yield meeting

    def _element_url(self, **params):
        return f"{self.element_url}?{urlencode({**params, **self.element_params})}"

    @staticmethod
    def _clean(text):
        return re.sub(r"\s+", " ", text).strip()

    def _parse_description(self, response):
        """All text of the event's description, keeping its line breaks.
        Links keep their text, so "Join by Computer: <a>https://...</a>" stays on
        one line."""
        html = response.css(".fsDescription").get() or ""
        # Line breaks, paragraphs, divs and list items each start a new line
        html = re.sub(
            r"<br\s*/?>|</?(?:div|p|li|ul|ol|h\d)\b[^>]*>", "\n", html, flags=re.I
        )
        text = replace_entities(remove_tags(html))
        lines = [self._clean(line) for line in text.split("\n")]
        return "\n".join(line for line in lines if line)

    def _parse_classification(self, title):
        title = title.lower()
        if "committee" in title:
            return COMMITTEE
        if "hearing" in title or "community meeting" in title:
            return FORUM
        return BOARD

    def _parse_time(self, response, css_class):
        """Naive Detroit datetime from a time element like
        <time datetime="2026-11-10T17:00:00-05:00">. A time in another offset,
        like UTC, is converted to Detroit time first."""
        value = response.css(f".fsEventDetails time.{css_class}::attr(datetime)").get()
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            self.logger.warning(
                "Unparseable %s %r at %s", css_class, value, response.url
            )
            return None
        if parsed.tzinfo:
            parsed = parsed.astimezone(ZoneInfo(self.timezone))
        return parsed.replace(tzinfo=None)

    def _parse_location(self, response, description):
        text = self._clean(" ".join(response.css(".fsLocation ::text").getall()))
        if not text:
            # Some events only list the location in the description, as
            # "Location: ..." and "Address: ..." lines
            name = re.search(r"^Location:\s*(.+)$", description, re.M)
            address = re.search(r"^Address:\s*(.+)$", description, re.M)
            return {
                "name": name.group(1) if name else "TBD",
                "address": address.group(1) if address else "",
            }
        # Add missing spaces, like in "Grand Blvd.Detroit"
        text = re.sub(r"\.(?=[A-Z])", ". ", text)

        street_number = self.street_number_re.search(text)
        if not street_number:
            # A venue without its address, like "Fisher Building, 12th Floor"
            address = next(
                (
                    address
                    for venue, address in self.known_addresses.items()
                    if venue in text.lower()
                ),
                "",
            )
            return {"name": text, "address": address}

        name = text[: street_number.start()].strip(" ,")
        address = text[street_number.start() :]
        if not name:
            # The venue name is often only in the description, as
            # "In-Person Meeting: Mumford High School 17525 Wyoming St ..."
            name_match = re.search(
                r"In-Person Meeting:\s*(.+?),?\s+" + street_number.group(1) + r"\b",
                description,
            )
            if name_match:
                name = name_match.group(1)
        return {"name": name, "address": address}

    # BoardDocs: agenda links only

    def _request_boarddocs_list(self, index=0):
        """Request one committee's meetings list at a time, then the calendar once
        the last list is in"""
        if index >= len(self.boarddocs_committee_ids):
            self.logger.info(
                "BoardDocs meetings loaded for %d dates", len(self.boarddocs_meetings)
            )
            yield from self._calendar_requests()
            return
        yield Request(
            f"{self.boarddocs_url}/BD-GetMeetingsList?open",
            method="POST",
            body=f"current_committee_id={self.boarddocs_committee_ids[index]}",
            headers=self.boarddocs_headers,
            callback=self._parse_boarddocs_list,
            errback=self._boarddocs_list_failed,
            cb_kwargs={"index": index},
            dont_filter=True,
        )

    def _parse_boarddocs_list(self, response, index):
        """Store the meetings of one committee's list, then request the next"""
        try:
            meetings = response.json()
        except ValueError:
            self.logger.warning(
                "Unreadable BoardDocs meetings for committee %s",
                self.boarddocs_committee_ids[index],
            )
            meetings = []
        # The list ends with an empty object
        for meeting in meetings:
            if (
                isinstance(meeting, dict)
                and meeting.get("numberdate")
                and meeting.get("unique")
            ):
                self.boarddocs_meetings[meeting["numberdate"]][meeting["unique"]] = (
                    meeting.get("name", "")
                )
        yield from self._request_boarddocs_list(index=index + 1)

    def _boarddocs_list_failed(self, failure):
        """Skip a committee whose list failed, so its meetings have no agenda
        link, and go on to the next"""
        index = failure.request.cb_kwargs["index"]
        self.logger.warning(
            "BoardDocs meetings for committee %s failed: %r",
            self.boarddocs_committee_ids[index],
            failure.value,
        )
        yield from self._request_boarddocs_list(index=index + 1)

    def _boarddocs_links(self, title, start):
        """Link to the meeting's BoardDocs agenda, which has its attachments.

        BoardDocs titles differ from the calendar's ("Regular Board Meeting" vs
        "DPSCD Regular Board Meeting"), so meetings are matched by date, and by the
        title words they share when there's more than one meeting that day.
        """
        words = self._title_words(title)
        scored = []
        for boarddocs_id, name in self.boarddocs_meetings.get(
            start.strftime("%Y%m%d"), {}
        ).items():
            name_words = self._title_words(name)
            shared = len(words & name_words)
            if shared:
                scored.append((shared / len(words | name_words), boarddocs_id))
        if not scored:
            return []
        scored.sort(reverse=True)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            self.logger.warning(
                "Several BoardDocs agendas match %s on %s", title, start.date()
            )
            return []
        return [
            {
                "title": "Agenda",
                "href": f"{self.boarddocs_url}/goto?open&id={scored[0][1]}",
            }
        ]

    def _title_words(self, title):
        """Distinguishing words of a title, without plurals ("Academics")"""
        words = {
            re.sub(r"s$", "", word) for word in re.findall(r"[a-z]+", title.lower())
        }
        return words - self.title_stop_words

