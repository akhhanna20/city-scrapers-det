import asyncio
from datetime import datetime, time
from os.path import dirname, join
from unittest.mock import AsyncMock, MagicMock, patch

import pytest  # noqa
from city_scrapers_core.constants import BOARD, COMMITTEE, FORUM, PASSED, TENTATIVE
from city_scrapers_core.items import Meeting
from freezegun import freeze_time
from playwright.async_api import Error as PlaywrightError
from scrapy import signals
from scrapy.http import HtmlResponse
from scrapy.utils.test import get_crawler

from city_scrapers.spiders.det_board_of_education import (
    DetBoardOfEducationSourceError,
    DetBoardOfEducationSpider,
)

calendar_url = "https://www.detroitk12.org/about-dpscd/calendar"
boarddocs_url = "https://go.boarddocs.com/mi/detroit/Board.nsf"


def read_file(name):
    with open(join(dirname(__file__), "files", name), encoding="utf-8") as f:
        return f.read()


def boarddocs_detail(name, description):
    """A BoardDocs meeting's details, as BD-GetMeeting returns them"""
    return (
        f'<div role="heading" class="meeting-name">{name}</div>'
        f'<div class="meeting-date">-</div>'
        f'<div class="meeting-description">{description}</div>'
    )


# The November 2026 calendar grid: a Special and a Regular Board Meeting on Nov 10,
# a retreat on Nov 13, and the Committee of the Whole on Nov 23
calendar_html = read_file("det_board_of_education.html")

# What fetch_boarddocs_js returns for the meetings lists: the Board of Education
# list (Nov 13, two on Nov 10, and Oct 13), and a committee whose call CloudFront
# blocked
boarddocs_results = [
    {
        "key": "A4EP6J588C05",
        "status": 200,
        "text": read_file("det_board_of_education_boarddocs.json"),
    },
    {"key": "AV3P665B8A5C", "status": 403, "text": "<html>blocked</html>"},
]

# ...and for each meeting's details
boarddocs_details = [
    {
        "key": "DV6JZY4F3A1B",
        "status": 200,
        "text": read_file("det_board_of_education_boarddocs_meeting.html"),
    },
    {
        "key": "DZNLDL5611B1",
        "status": 200,
        "text": boarddocs_detail(
            "Special Board Meeting - Summer Levy Hearing",
            "5:00 p.m.<br>-<br>In-Person Meeting:<br>Fisher Building<br>"
            "3011 W. Grand Boulevard, 12th Floor Conference Room<br>"
            "Detroit, MI 48202<br>-<br>How to View Online:<br>Log on",
        ),
    },
    {
        "key": "DZFMPF5BBE7A",
        "status": 200,
        "text": boarddocs_detail(
            "Special Board Meeting - Board Retreat",
            "9:00 a.m.<br>-<br>In-Person Meeting:<br>"
            "Fisher Building 12th Floor Conference Room<br>3011 W. Grand Blvd.<br>"
            "Detroit, Michigan 48202<br>-",
        ),
    },
    {
        "key": "DV6JXD4F2E83",
        "status": 200,
        "text": boarddocs_detail(
            "Regular Board Meeting",
            "Virtual only<br>-<br>Public comment closes at 6:00 p.m.",
        ),
    },
]


def make_spider(details=boarddocs_details):
    spider = DetBoardOfEducationSpider()
    spider._read_boarddocs_results(boarddocs_results)
    spider._read_boarddocs_details(details)
    return spider


def calendar_response(html=calendar_html):
    return HtmlResponse(url=calendar_url, body=html, encoding="utf-8")


with freeze_time("2026-12-02"):
    spider = make_spider()
    calendar_items = list(spider.parse(calendar_response()))
    boarddocs_items = list(spider.parse_boarddocs())

special, regular, retreat, committee = calendar_items
(october,) = boarddocs_items


def load_with_browser(spider, calendar):
    """Run the load_with_browser callback with this calendar page HTML from
    Firefox (None if it couldn't be opened)"""

    async def collect():
        with patch.object(spider, "_run_browser", AsyncMock(return_value=calendar)):
            return [output async for output in spider.load_with_browser(None)]

    return asyncio.run(collect())


def test_start_requests():
    # BoardDocs and the calendar are loaded in Firefox, by the load_with_browser
    # callback
    requests = list(DetBoardOfEducationSpider().start_requests())
    assert len(requests) == 1
    assert requests[0].url == "data:,"
    assert requests[0].callback.__name__ == "load_with_browser"


# BoardDocs meetings lists


def test_boarddocs_meetings():
    # The empty object at the end of the list is skipped
    assert sum(len(m) for m in spider.boarddocs_meetings.values()) == 4
    assert spider.boarddocs_meetings["20261110"] == [
        ("Regular Board Meeting", "DV6JZY4F3A1B"),
        ("Special Board Meeting - Summer Levy Hearing", "DZNLDL5611B1"),
    ]
    assert spider.boarddocs_committees["DV6JZY4F3A1B"] == "A4EP6J588C05"


def test_boarddocs_meetings_are_logged(caplog):
    # Only the committee that loaded is logged as loaded; the blocked one is a
    # warning
    caplog.set_level("INFO")
    DetBoardOfEducationSpider()._read_boarddocs_results(boarddocs_results)
    loaded = [r.message for r in caplog.records if r.levelname == "INFO"]
    assert loaded == [
        "BoardDocs meetings for committee A4EP6J588C05: 4 loaded, latest 20261113"
    ]


def test_empty_boarddocs_list_is_logged(caplog):
    caplog.set_level("INFO")
    DetBoardOfEducationSpider()._read_boarddocs_results(
        [{"key": "ASYP7U6348D3", "status": 200, "text": "[{}]"}]
    )
    assert (
        "BoardDocs meetings for committee ASYP7U6348D3: 0 loaded, latest None"
        in caplog.text
    )


def test_blocked_boarddocs_list_is_counted(caplog):
    blocked_spider = DetBoardOfEducationSpider()
    blocked_spider._read_boarddocs_results(boarddocs_results[1:])
    assert blocked_spider.boarddocs_meetings == {}
    assert blocked_spider._failed_requests == 1
    assert "committee AV3P665B8A5C returned 403" in caplog.text


def test_unreadable_boarddocs_list_is_counted(caplog):
    error_spider = DetBoardOfEducationSpider()
    error_spider._read_boarddocs_results(
        [{"key": "A4EP6J588C05", "status": 200, "text": "<html>"}]
    )
    assert error_spider.boarddocs_meetings == {}
    assert error_spider._failed_requests == 1
    assert "Unreadable BoardDocs meetings" in caplog.text


def test_meeting_in_two_committees_is_kept_once():
    twice_spider = DetBoardOfEducationSpider()
    twice_spider._read_boarddocs_results(
        [
            boarddocs_results[0],
            {**boarddocs_results[0], "key": "DQ9NPE60E27A"},
        ]
    )
    assert sum(len(m) for m in twice_spider.boarddocs_meetings.values()) == 4
    assert twice_spider.boarddocs_committees["DV6JZY4F3A1B"] == "A4EP6J588C05"


def test_boarddocs_ids_in_range():
    range_spider = DetBoardOfEducationSpider()
    range_spider.boarddocs_meetings.update(
        {
            "20241130": [("Too old", "OLD")],
            "20241201": [("First", "FIRST")],
            "20271231": [("Last", "LAST")],
            "20280101": [("Too far", "FAR")],
        }
    )
    with freeze_time("2026-12-02"):
        assert range_spider._boarddocs_ids_in_range() == ["FIRST", "LAST"]
    # 01:00 UTC on December 1 is still November 30 in Detroit
    with freeze_time("2026-12-01 01:00:00"):
        assert range_spider._boarddocs_ids_in_range() == ["OLD", "FIRST"]


# BoardDocs meeting details


def test_boarddocs_details_are_stored():
    assert set(spider.boarddocs_details) == {
        "DV6JZY4F3A1B",
        "DZNLDL5611B1",
        "DZFMPF5BBE7A",
        "DV6JXD4F2E83",
    }


@pytest.mark.parametrize(
    "result",
    [
        {"key": "DV6JZY4F3A1B", "status": 403, "text": "<html>blocked</html>"},
        # What BoardDocs answers without the committee
        {"key": "DV6JZY4F3A1B", "status": 200, "text": "<div>Not found</div>"},
        {"key": "DV6JZY4F3A1B", "status": 0, "text": "", "error": "skipped"},
    ],
)
def test_failed_boarddocs_details_are_counted(result, caplog):
    failed_spider = DetBoardOfEducationSpider()
    failed_spider._read_boarddocs_details([result])
    assert failed_spider.boarddocs_details == {}
    assert failed_spider._failed_requests == 1
    assert "BoardDocs meeting DV6JZY4F3A1B returned" in caplog.text


def test_block_page_is_logged(caplog):
    # The start of the 403 page, which says who blocked the call
    DetBoardOfEducationSpider()._read_boarddocs_details(
        [
            {
                "key": "DV6JZY4F3A1B",
                "status": 403,
                "text": "<html><h1>403 ERROR</h1><h2>The request could not be "
                "satisfied.</h2> Generated by cloudfront (CloudFront)</html>",
            }
        ]
    )
    assert (
        "BoardDocs meeting DV6JZY4F3A1B returned 403 with 112 bytes: 403 ERROR The "
        "request could not be satisfied. Generated by cloudfront (CloudFront)"
    ) in caplog.text


@pytest.mark.parametrize(
    "lines,expected",
    [
        (["5:30 p.m.", "-", "In-Person Meeting:"], time(17, 30)),
        (["4:30 pm", "Member Monique Bryant, Chair"], time(16, 30)),
        (["4:30 P.M."], time(16, 30)),
        (["10:00 a.m."], time(10, 0)),
        (["12:00 p.m."], time(12, 0)),
        (["9 am"], time(9, 0)),
        # Times after the first section aren't the meeting's
        (["Virtual only", "-", "Registration closes at 6:00 p.m."], None),
    ],
)
def test_boarddocs_time(lines, expected):
    assert spider._parse_boarddocs_time(lines) == expected


@pytest.mark.parametrize(
    "lines,expected",
    [
        (
            [
                "In-Person Meeting:",
                "Samuel C. Mumford High School",
                "17525 Wyoming Avenue",
                "Detroit, Michigan 48221",
                "Board of Education",
                "-",
            ],
            {
                "name": "Samuel C. Mumford High School",
                "address": "17525 Wyoming Avenue, Detroit, Michigan 48221",
            },
        ),
        (
            [
                "In-Person Meeting:",
                "Fisher Building",
                "3011 W. Grand Boulevard, Concourse Level Conference Room",
                "Detroit, MI 48202",
                "-",
            ],
            {
                "name": "Fisher Building, Concourse Level Conference Room",
                "address": "3011 W. Grand Boulevard, Detroit, MI 48202",
            },
        ),
        (
            ["In-Person Meeting: Fisher Building, 12th Floor", "-"],
            {
                "name": "Fisher Building, 12th Floor",
                "address": "3011 W. Grand Blvd., Detroit, MI 48202",
            },
        ),
        (
            [
                "In-Person Meeting:",
                "Police Safety Headquarters",
                "8500 Cameron St.",
                "Detroit, MI 48211",
                "How to Make an In-Person Public Comment:",
            ],
            {
                "name": "Police Safety Headquarters",
                "address": "8500 Cameron St., Detroit, MI 48211",
            },
        ),
        # The place after the time, without the "In-Person Meeting:" heading
        (
            [
                "5:30 p.m.",
                "Renaissance High School",
                "6565 Outer Drive West",
                "Detroit, MI 48235",
                "Board of Education",
                "How to View Online:",
            ],
            {
                "name": "Renaissance High School",
                "address": "6565 Outer Drive West, Detroit, MI 48235",
            },
        ),
        # ...but without a street address, the first lines aren't a place
        (
            ["5:30 p.m.", "Member Monique Bryant, Chair", "-"],
            {"name": "TBD", "address": ""},
        ),
        (["Virtual only", "-"], {"name": "TBD", "address": ""}),
    ],
)
def test_boarddocs_location(lines, expected):
    assert spider._parse_boarddocs_location(lines) == expected


# Meetings from the calendar page


def test_calendar_meetings():
    # Board and committee meetings of the month only, without school events
    assert [(m["title"], m["start"]) for m in calendar_items] == [
        ("Special Board Meeting - Summer Levy Hearing", datetime(2026, 11, 10, 17)),
        ("Regular Board Meeting", datetime(2026, 11, 10, 17, 30)),
        ("Special Board Meeting - Board Retreat", datetime(2026, 11, 13, 9)),
        ("Committee of the Whole Meeting", datetime(2026, 11, 23, 16, 30)),
    ]
    assert all(isinstance(m, Meeting) for m in calendar_items)


def test_calendar_end():
    # From the event's UTC times, in Detroit time
    assert regular["end"] == datetime(2026, 11, 10, 21, 0)
    assert committee["end"] == datetime(2026, 11, 23, 18, 30)


def test_calendar_meeting_details_from_boarddocs():
    assert regular["location"] == {
        "name": "Samuel C. Mumford High School",
        "address": "17525 Wyoming Avenue, Detroit, Michigan 48221",
    }
    lines = regular["description"].split("\n\n")
    assert lines[:2] == ["5:30 p.m.", "In-Person Meeting:"]
    assert "Join by Computer: https://bit.ly/DPSCDBoardMeetings " in (
        regular["description"]
    )
    assert "<" not in regular["description"]
    assert "-" not in lines
    assert regular["links"] == [
        {"title": "Agenda", "href": f"{boarddocs_url}/goto?open&id=DV6JZY4F3A1B"}
    ]
    assert regular["source"] == calendar_url
    assert regular["time_notes"] == ""


def test_calendar_meeting_not_on_boarddocs():
    # Posted on the calendar before BoardDocs: no place or agenda yet
    assert committee["location"] == {"name": "TBD", "address": ""}
    assert committee["description"] == ""
    assert committee["links"] == []
    assert committee["classification"] == COMMITTEE


def test_calendar_title_without_dpscd():
    # So it keeps its id once BoardDocs posts it as "Regular Board Meeting"
    unmatched_spider = DetBoardOfEducationSpider()
    with freeze_time("2026-12-02"):
        meetings = list(unmatched_spider.parse(calendar_response()))
    assert meetings[1]["title"] == "Regular Board Meeting"
    assert meetings[0]["title"] == "Special Board Meeting"


def test_calendar_event_spanning_days_is_kept_once():
    day = calendar_html.split('<div class="fsCalendarDaybox fsStateHasEvents">')[2]
    event = day[day.index("<a ") : day.index("</a>") + 4]
    html = (
        '<div class="fsCalendar">'
        f'<div class="fsCalendarDaybox">{event}</div>'
        f'<div class="fsCalendarDaybox">{event}</div></div>'
    )
    assert len(list(spider.parse(calendar_response(html)))) == 1


def test_changed_calendar_page_is_counted(caplog):
    changed_spider = DetBoardOfEducationSpider()
    assert list(changed_spider.parse(calendar_response("<html></html>"))) == []
    assert changed_spider._failed_requests == 1
    assert "No calendar found" in caplog.text


def test_calendar_meetings_are_not_repeated_from_boarddocs():
    # Only the Oct 13 meeting isn't on the calendar
    assert spider._calendar_boarddocs_ids == {
        "DZNLDL5611B1",
        "DV6JZY4F3A1B",
        "DZFMPF5BBE7A",
    }


# Meetings from BoardDocs


def test_boarddocs_meeting():
    assert october["title"] == "Regular Board Meeting"
    assert october["source"] == f"{boarddocs_url}/goto?open&id=DV6JXD4F2E83"
    assert october["links"] == [
        {"title": "Agenda", "href": f"{boarddocs_url}/goto?open&id=DV6JXD4F2E83"}
    ]
    assert october["end"] is None
    assert october["classification"] == BOARD
    assert october["status"] == PASSED


def test_boarddocs_meeting_without_time():
    assert october["start"] == datetime(2026, 10, 13, 0, 0)
    assert october["time_notes"] == "See the agenda for the time"
    assert october["location"] == {"name": "TBD", "address": ""}


def test_all_boarddocs_meetings_without_calendar():
    # The calendar page failed: every meeting comes from BoardDocs, with its time
    # from the description
    with freeze_time("2026-12-02"):
        meetings = list(make_spider().parse_boarddocs())
    assert [(m["title"], m["start"]) for m in meetings] == [
        ("Regular Board Meeting", datetime(2026, 10, 13, 0, 0)),
        ("Regular Board Meeting", datetime(2026, 11, 10, 17, 30)),
        ("Special Board Meeting - Summer Levy Hearing", datetime(2026, 11, 10, 17)),
        ("Special Board Meeting - Board Retreat", datetime(2026, 11, 13, 9)),
    ]
    assert meetings[2]["classification"] == FORUM
    assert meetings[3]["location"] == {
        "name": "Fisher Building 12th Floor Conference Room",
        "address": "3011 W. Grand Blvd., Detroit, Michigan 48202",
    }


def test_boarddocs_meeting_without_details_is_kept():
    # CloudFront blocked its details call: the meeting is still scraped from the
    # meetings list, with its date, title and agenda, but no time or place
    with freeze_time("2026-12-02"):
        meetings = list(make_spider(boarddocs_details[:1]).parse_boarddocs())
    assert [(m["title"], m["start"]) for m in meetings] == [
        ("Regular Board Meeting", datetime(2026, 10, 13, 0, 0)),
        ("Regular Board Meeting", datetime(2026, 11, 10, 17, 30)),
        ("Special Board Meeting - Summer Levy Hearing", datetime(2026, 11, 10, 0, 0)),
        ("Special Board Meeting - Board Retreat", datetime(2026, 11, 13, 0, 0)),
    ]
    levy = meetings[2]
    assert levy["time_notes"] == "See the agenda for the time"
    assert levy["location"] == {"name": "TBD", "address": ""}
    assert levy["description"] == ""
    assert levy["links"] == [
        {"title": "Agenda", "href": f"{boarddocs_url}/goto?open&id=DZNLDL5611B1"}
    ]


def test_calendar_meeting_without_boarddocs_details():
    # Times from the calendar, and the title and agenda from BoardDocs' list
    with freeze_time("2026-12-02"):
        meetings = list(make_spider(boarddocs_details[:1]).parse(calendar_response()))
    assert meetings[0]["title"] == "Special Board Meeting - Summer Levy Hearing"
    assert meetings[0]["start"] == datetime(2026, 11, 10, 17)
    assert meetings[0]["location"] == {"name": "TBD", "address": ""}
    assert meetings[0]["links"] == [
        {"title": "Agenda", "href": f"{boarddocs_url}/goto?open&id=DZNLDL5611B1"}
    ]


def test_boarddocs_meeting_outside_scraped_months_is_skipped():
    old_spider = make_spider()
    with freeze_time("2029-01-01"):
        assert list(old_spider.parse_boarddocs()) == []


def test_tentative_status():
    with freeze_time("2026-11-01"):
        meeting = next(make_spider().parse(calendar_response()))
    assert meeting["status"] == TENTATIVE


def test_id():
    assert regular["id"] == (
        "det_board_of_education/202611101730/x/regular_board_meeting"
    )


@pytest.mark.parametrize(
    "title,start,boarddocs_id",
    [
        # Two BoardDocs meetings that day, told apart by title
        ("DPSCD Regular Board Meeting", datetime(2026, 11, 10, 17, 30), "DV6JZY4F3A1B"),
        ("DPSCD Special Board Meeting", datetime(2026, 11, 10, 17), "DZNLDL5611B1"),
        ("Special Board Meeting Retreat", datetime(2026, 11, 13, 9), "DZFMPF5BBE7A"),
        # Only the generic words "board" and "meeting" in common
        ("DPSCD Board Community Meeting", datetime(2026, 11, 10, 17), None),
        # No BoardDocs meeting that day
        ("DPSCD Regular Board Meeting", datetime(2026, 12, 8, 17, 30), None),
    ],
)
def test_boarddocs_matching(title, start, boarddocs_id):
    assert spider._match_boarddocs(title, start) == boarddocs_id


# Loading in Firefox


def test_load_with_browser():
    browser_spider = make_spider()
    with freeze_time("2026-12-02"):
        output = load_with_browser(browser_spider, calendar_html)
    assert [dict(o) for o in output] == [
        dict(m) for m in calendar_items + boarddocs_items
    ]
    assert browser_spider._meetings_parsed == 5


def test_load_with_browser_without_calendar():
    browser_spider = make_spider()
    with freeze_time("2026-12-02"):
        output = load_with_browser(browser_spider, None)
    assert len(output) == 4
    assert all("boarddocs" in o["source"] for o in output)


def test_browser_failure_is_counted(caplog):
    failing_spider = DetBoardOfEducationSpider()
    with patch(
        "city_scrapers.spiders.det_board_of_education.async_playwright",
        side_effect=PlaywrightError("Executable doesn't exist"),
    ):
        assert asyncio.run(failing_spider._run_browser()) is None
    assert failing_spider._failed_requests == 1
    assert "Couldn't start Firefox" in caplog.text


def boarddocs_browser(*evaluate_results):
    """A Firefox stand-in whose BoardDocs page returns these results from each
    fetch_boarddocs_js call"""
    page = MagicMock()
    page.goto = AsyncMock()
    page.evaluate = AsyncMock(side_effect=list(evaluate_results))
    browser = MagicMock()
    browser.new_page = AsyncMock(return_value=page)
    return browser, page


def test_fetch_boarddocs():
    fetch_spider = DetBoardOfEducationSpider()
    browser, page = boarddocs_browser(boarddocs_results, boarddocs_details)
    with freeze_time("2026-12-02"):
        asyncio.run(fetch_spider._fetch_boarddocs(browser))

    page.goto.assert_awaited_once()
    assert page.goto.await_args.args[0] == f"{boarddocs_url}/Public"
    lists_call, details_call = page.evaluate.await_args_list
    lists = lists_call.args[1]["calls"]
    assert [c["key"] for c in lists] == fetch_spider.boarddocs_committee_ids
    assert lists[0] == {
        "key": "A4EP6J588C05",
        "path": "BD-GetMeetingsList",
        "body": "current_committee_id=A4EP6J588C05",
    }
    # Each meeting's details, newest first, so a block partway through leaves the
    # oldest meetings without details. With its committee.
    details = details_call.args[1]["calls"]
    assert [c["key"] for c in details] == [
        "DZFMPF5BBE7A",  # Nov 13
        "DZNLDL5611B1",  # Nov 10
        "DV6JZY4F3A1B",  # Nov 10
        "DV6JXD4F2E83",  # Oct 13
    ]
    assert details[-1] == {
        "key": "DV6JXD4F2E83",
        "path": "BD-GetMeeting",
        "body": "id=DV6JXD4F2E83&current_committee_id=A4EP6J588C05",
    }
    assert details_call.args[1]["delayMs"] == 2000
    # A blocked call waits 90 seconds and is tried again, 3 times at most
    assert details_call.args[1]["pauseMs"] == 90000
    assert details_call.args[1]["maxPauses"] == 3
    assert len(fetch_spider.boarddocs_details) == 4
    # The blocked committee list
    assert fetch_spider._failed_requests == 1


def test_boarddocs_pauses_are_logged(caplog):
    caplog.set_level("INFO")
    page = MagicMock()
    page.evaluate = AsyncMock(
        return_value=[
            {**boarddocs_details[0], "pauses": 1},
            {**boarddocs_details[1], "pauses": 0},
        ]
    )
    asyncio.run(
        DetBoardOfEducationSpider()._call_boarddocs(
            page, [("DV6JZY4F3A1B", "BD-GetMeeting", {"id": "DV6JZY4F3A1B"})]
        )
    )
    assert [r.message for r in caplog.records] == [
        "BoardDocs call for DV6JZY4F3A1B paused 1 time(s) after failing, then "
        "returned 200"
    ]


def test_fetch_boarddocs_without_meetings_makes_no_details_call():
    fetch_spider = DetBoardOfEducationSpider()
    browser, page = boarddocs_browser(boarddocs_results[1:])
    asyncio.run(fetch_spider._fetch_boarddocs(browser))
    assert page.evaluate.await_count == 1


def test_boarddocs_page_failure_is_counted(caplog):
    failing_spider = DetBoardOfEducationSpider()
    browser = MagicMock()
    browser.new_page = AsyncMock(side_effect=PlaywrightError("Timeout"))
    asyncio.run(failing_spider._fetch_boarddocs(browser))
    assert failing_spider._failed_requests == 1
    assert "Couldn't load BoardDocs in Firefox" in caplog.text


def calendar_browser(titles):
    """A Firefox stand-in whose calendar page has these titles as Cloudflare's
    check runs"""
    page = MagicMock()
    page.goto = AsyncMock(return_value=MagicMock(status=403))
    page.title = AsyncMock(side_effect=titles)
    page.context.cookies = AsyncMock(return_value=[{"name": "__cf_bm"}])
    page.wait_for_timeout = AsyncMock()
    page.content = AsyncMock(return_value=calendar_html)
    browser = MagicMock()
    browser.new_page = AsyncMock(return_value=page)
    return browser, page


def test_calendar_in_firefox(caplog):
    caplog.set_level("INFO")
    calendar_spider = DetBoardOfEducationSpider()
    browser, page = calendar_browser(
        # Cloudflare's check, the page reloading, then the calendar, and its
        # title read again for the log
        [
            "Just a moment...",
            PlaywrightError("reloading"),
            "Calendar | DPSCD",
            "Calendar | DPSCD",
        ]
    )
    page.context.cookies.return_value = [{"name": "__cf_bm"}, {"name": "cf_clearance"}]
    assert asyncio.run(calendar_spider._fetch_calendar(browser)) == calendar_html
    assert page.goto.await_args.args[0] == calendar_url
    assert page.wait_for_timeout.await_count == 2
    assert (
        f"Firefox opened {calendar_url}: first status 403, "
        "title 'Calendar | DPSCD', cf_clearance set, cookies __cf_bm, cf_clearance"
    ) in caplog.text
    assert calendar_spider._failed_requests == 0


def test_calendar_challenge_not_passed(caplog):
    calendar_spider = DetBoardOfEducationSpider()
    browser, page = calendar_browser(None)
    page.title = AsyncMock(return_value="Just a moment...")
    assert asyncio.run(calendar_spider._fetch_calendar(browser)) is None
    assert page.wait_for_timeout.await_count == calendar_spider.challenge_wait_seconds
    page.content.assert_not_awaited()
    assert calendar_spider._failed_requests == 1
    assert "Cloudflare's check didn't pass in Firefox" in caplog.text


def test_calendar_page_failure_is_counted(caplog):
    calendar_spider = DetBoardOfEducationSpider()
    browser, page = calendar_browser(None)
    page.goto = AsyncMock(side_effect=PlaywrightError("Timeout 30000ms exceeded"))
    assert asyncio.run(calendar_spider._fetch_calendar(browser)) is None
    assert calendar_spider._failed_requests == 1
    assert "Couldn't load the calendar in Firefox" in caplog.text


# Reporting a blocked or empty run to Sentry


def make_crawler_spider():
    """A spider attached to a test crawler, with the spider_error signals it sends
    (the ones scrapy_sentry_errors sends to Sentry) collected in a list"""
    # The tests don't run a crawl, so the spider's asyncio reactor isn't installed
    with patch.dict(
        DetBoardOfEducationSpider.custom_settings, {"TWISTED_REACTOR": None}
    ):
        crawler = get_crawler(DetBoardOfEducationSpider)
    crawler_spider = DetBoardOfEducationSpider.from_crawler(crawler)
    errors = []

    def collect(failure, response, spider):
        errors.append(failure)

    # weak=False: the signal keeps only a weak reference to collect otherwise
    crawler.signals.connect(collect, signal=signals.spider_error, weak=False)
    return crawler, crawler_spider, errors


def close_spider(crawler, crawler_spider, reason="finished"):
    crawler.signals.send_catch_log(
        signal=signals.spider_closed, spider=crawler_spider, reason=reason
    )


def test_blocked_boarddocs_is_reported(caplog):
    crawler, crawler_spider, errors = make_crawler_spider()
    # Every committee list blocked, and the calendar page too
    crawler_spider._read_boarddocs_results(
        [
            {"key": committee_id, "status": 403, "text": "<html>blocked</html>"}
            for committee_id in crawler_spider.boarddocs_committee_ids
        ]
    )
    crawler_spider._failed_requests += 1
    close_spider(crawler, crawler_spider)

    assert len(errors) == 1
    error = errors[0].value
    assert isinstance(error, DetBoardOfEducationSourceError)
    assert str(error) == (
        "det_board_of_education: 7 failed request(s); "
        "0 meetings parsed (finish_reason=finished, meetings=0)"
    )
    assert any(
        r.levelname == "ERROR" and "0 meetings parsed" in r.message
        for r in caplog.records
    )
    stat = "spider_exceptions/DetBoardOfEducationSourceError"
    assert crawler.stats.get_value(stat) == 1


def test_some_failed_calls_are_reported():
    # Meetings were found, but a failed details call means one is missing its
    # time and place
    crawler, crawler_spider, errors = make_crawler_spider()
    crawler_spider._read_boarddocs_results(boarddocs_results[:1])
    crawler_spider._read_boarddocs_details(
        boarddocs_details[:1]
        + [{"key": "DZNLDL5611B1", "status": 403, "text": "blocked"}]
    )
    with freeze_time("2026-12-02"):
        list(crawler_spider.parse_boarddocs())
    close_spider(crawler, crawler_spider)
    assert [str(e.value) for e in errors] == [
        "det_board_of_education: 1 failed request(s) "
        "(finish_reason=finished, meetings=4)"
    ]


def test_empty_run_is_reported():
    # Nothing failed, but nothing was found either, like the 0-byte staging feed
    crawler, crawler_spider, errors = make_crawler_spider()
    close_spider(crawler, crawler_spider)
    assert [str(e.value) for e in errors] == [
        "det_board_of_education: 0 meetings parsed "
        "(finish_reason=finished, meetings=0)"
    ]


def test_successful_run_is_not_reported():
    crawler, crawler_spider, errors = make_crawler_spider()
    crawler_spider._read_boarddocs_results(boarddocs_results[:1])
    crawler_spider._read_boarddocs_details(boarddocs_details)
    with freeze_time("2026-12-02"):
        list(crawler_spider.parse(calendar_response()))
        list(crawler_spider.parse_boarddocs())
    close_spider(crawler, crawler_spider)
    assert errors == []


def test_stopped_run_without_failures_is_not_reported():
    # A run stopped on purpose (closespider, Ctrl-C) isn't a source problem
    crawler, crawler_spider, errors = make_crawler_spider()
    close_spider(crawler, crawler_spider, reason="shutdown")
    assert errors == []
