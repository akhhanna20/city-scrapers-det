import asyncio
from datetime import datetime
from os.path import dirname, join
from unittest.mock import AsyncMock, MagicMock, patch

import pytest  # noqa
from city_scrapers_core.constants import BOARD, FORUM, PASSED, TENTATIVE
from city_scrapers_core.items import Meeting
from freezegun import freeze_time
from playwright.async_api import Error as PlaywrightError
from scrapy import Request, signals
from scrapy.http import HtmlResponse, Response
from scrapy.spidermiddlewares.httperror import HttpError
from scrapy.utils.test import get_crawler
from twisted.internet.error import TimeoutError
from twisted.python.failure import Failure

from city_scrapers.spiders.det_board_of_education import (
    DetBoardOfEducationSourceError,
    DetBoardOfEducationSpider,
)

spider = DetBoardOfEducationSpider()
element_url = "https://www.detroitk12.org/fs/elements/87542"
source = "https://www.detroitk12.org/about-dpscd/calendar?cal_date=2026-11-01"
boarddocs_url = "https://go.boarddocs.com/mi/detroit/Board.nsf"


def file_response(name, url):
    with open(join(dirname(__file__), "files", name), "rb") as f:
        return HtmlResponse(url=url, body=f.read(), encoding="utf-8")


# What fetch_meetings_js returns from the browser: the Board of Education list
# from the fixture, and a committee whose call CloudFront blocked
with open(
    join(dirname(__file__), "files", "det_board_of_education_boarddocs.json")
) as f:
    boarddocs_results = [
        {"committeeId": "A4EP6J588C05", "status": 200, "text": f.read()},
        {"committeeId": "AV3P665B8A5C", "status": 403, "text": "<html>blocked</html>"},
    ]


def load_with_browser(spider, boarddocs, calendar=None):
    """Run the load_with_browser callback with these results from Firefox. No
    calendar results means Firefox couldn't open the calendar."""

    async def collect():
        with patch.object(
            spider, "_run_browser", AsyncMock(return_value=(boarddocs, calendar))
        ):
            return [output async for output in spider.load_with_browser(None)]

    return asyncio.run(collect())


calendar_response = file_response(
    "det_board_of_education_calendar.html", f"{element_url}?cal_date=2026-11-01"
)
detail_response = file_response(
    "det_board_of_education.html",
    f"{element_url}?occur_id=5199172_2026-11-10T22:30:00Z_2026-11-11T02:00:00Z",
)
location_detail_response = file_response(
    "det_board_of_education_detail_location.html",
    f"{element_url}?occur_id=6886610_2026-03-18T21:00:00Z_2026-03-18T23:00:00Z",
)

with freeze_time("2026-12-02"):
    start_requests = list(spider.start_requests())
    # Without the calendar from Firefox, BoardDocs is followed by Scrapy's calendar
    # requests
    calendar_requests = load_with_browser(spider, boarddocs_results)
    detail_requests = list(spider.parse(calendar_response, source=source))
    item = next(spider.parse_detail(detail_response, source=source))
    location_item = next(spider.parse_detail(location_detail_response, source=source))


def test_start_requests():
    # BoardDocs and the calendar are loaded in Firefox, by the load_with_browser
    # callback
    assert len(start_requests) == 1
    assert start_requests[0].url == "data:,"
    assert start_requests[0].callback == spider.load_with_browser


def test_boarddocs_meetings():
    # The empty object at the end of the list is skipped
    assert sum(len(m) for m in spider.boarddocs_meetings.values()) == 4
    assert spider.boarddocs_meetings["20261110"] == [
        ("Regular Board Meeting", "DV6JZY4F3A1B"),
        ("Special Board Meeting - Summer Levy Hearing", "DZNLDL5611B1"),
    ]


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
        [{"committeeId": "ASYP7U6348D3", "status": 200, "text": "[{}]"}]
    )
    assert (
        "BoardDocs meetings for committee ASYP7U6348D3: 0 loaded, latest None"
        in caplog.text
    )


def test_blocked_boarddocs_call_is_reported(caplog):
    blocked_spider = DetBoardOfEducationSpider()
    blocked_spider._read_boarddocs_results(boarddocs_results[1:])
    assert blocked_spider.boarddocs_meetings == {}
    assert "committee AV3P665B8A5C returned 403" in caplog.text


def test_unreadable_boarddocs_is_reported(caplog):
    error_spider = DetBoardOfEducationSpider()
    error_spider._read_boarddocs_results(
        [{"committeeId": "A4EP6J588C05", "status": 200, "text": "<html>"}]
    )
    assert error_spider.boarddocs_meetings == {}
    assert "Unreadable BoardDocs meetings" in caplog.text


def test_calendar_loads_without_boarddocs():
    # Firefox or the public page failing returns no results
    no_boarddocs_spider = DetBoardOfEducationSpider()
    with freeze_time("2026-12-02"):
        requests = load_with_browser(no_boarddocs_spider, [])
    assert len(requests) == len(calendar_requests)
    assert no_boarddocs_spider.boarddocs_meetings == {}


def test_browser_failure_is_reported(caplog):
    # Without Firefox there's nothing from BoardDocs, and Scrapy requests the
    # calendar
    failing_spider = DetBoardOfEducationSpider()
    with patch(
        "city_scrapers.spiders.det_board_of_education.async_playwright",
        side_effect=PlaywrightError("Executable doesn't exist"),
    ):
        results = asyncio.run(failing_spider._run_browser())
    assert results == ([], None)
    assert "Couldn't start Firefox" in caplog.text


def test_boarddocs_page_failure_is_reported(caplog):
    browser = MagicMock()
    browser.new_page = AsyncMock(side_effect=PlaywrightError("Timeout"))
    results = asyncio.run(DetBoardOfEducationSpider()._fetch_boarddocs(browser))
    assert results == []
    assert "Couldn't load BoardDocs in Firefox" in caplog.text


def test_calendar_requests():
    # One request per month, from months_back before December 2026 to months_ahead
    # after it
    months = [r.cb_kwargs["source"][-10:] for r in calendar_requests]
    assert len(months) == spider.months_back + spider.months_ahead + 1
    assert months[0] == "2024-12-01"
    assert months[-1] == "2027-12-01"
    assert "cal_date=2024-12-01" in calendar_requests[0].url


def test_calendar_months_use_detroit_time():
    # 01:00 UTC on December 1 is still November 30 in Detroit
    with freeze_time("2026-12-01 01:00:00"):
        months = [r.cb_kwargs["source"][-10:] for r in spider._calendar_requests()]
    assert months[0] == "2024-11-01"
    assert months[-1] == "2027-11-01"


def test_detail_requests():
    # Board and committee meetings only, without all-day school events
    assert [r.url.split("occur_id=")[1][:7] for r in detail_requests] == [
        "6889366",  # DPSCD Special Board Meeting
        "5199172",  # DPSCD Regular Board Meeting
        "6889786",  # Special Board Meeting Retreat
        "6885534",  # Committee of the Whole Meeting
    ]
    assert all(r.cb_kwargs["source"] == source for r in detail_requests)


def test_requests_are_impersonated():
    # Without this, scrapy-impersonate falls back to Scrapy's own client, which
    # Cloudflare blocks
    for request in calendar_requests + detail_requests:
        assert request.meta["impersonate"] == "chrome"
    assert spider.custom_settings["DOWNLOAD_HANDLERS"]["https"] == (
        "scrapy_impersonate.ImpersonateDownloadHandler"
    )


def test_title():
    assert item["title"] == "DPSCD Regular Board Meeting"


def test_description():
    # All the text, a blank line between lines, with links kept as their text
    lines = item["description"].split("\n\n")
    assert lines[0] == (
        "In-Person Meeting: Mumford High School 17525 Wyoming St Detroit, MI 48221"
    )
    assert lines[2] == "https://www.detroitk12.org/boardmeeting"
    assert (
        "Join by Computer: https://bit.ly/DPSCDBoardMeetings "
        "(please copy and paste link)"
    ) in lines
    assert lines[-1].endswith(
        "please forward an email to the Board at board@detroitk12.org."
    )
    assert "<" not in item["description"]


def test_description_lines():
    # Divs and <br> tags each start a new line
    response = HtmlResponse(
        url=element_url,
        body=(
            '<div class="fsDescription"><div>In-Person Meeting: <br>King High '
            "School Auditorium<br>3200 E. Lafayette <br>Detroit, MI 48207 <br> "
            "</div><div>Join by Telephone: 1 (301) 715-8592</div></div>"
        ),
        encoding="utf-8",
    )
    assert spider._parse_description(response) == (
        "In-Person Meeting:\n\nKing High School Auditorium\n\n3200 E. Lafayette\n\n"
        "Detroit, MI 48207\n\nJoin by Telephone: 1 (301) 715-8592"
    )


def test_start():
    assert item["start"] == datetime(2026, 11, 10, 17, 30)


def test_end():
    assert item["end"] == datetime(2026, 11, 10, 21, 0)


@pytest.mark.parametrize(
    "value,expected",
    [
        # Detroit offsets in standard and daylight time are kept as they are
        ("2026-11-10T17:30:00-05:00", datetime(2026, 11, 10, 17, 30)),
        ("2026-03-18T17:00:00-04:00", datetime(2026, 3, 18, 17, 0)),
        # UTC is converted to Detroit time
        ("2026-11-10T22:30:00Z", datetime(2026, 11, 10, 17, 30)),
        ("2026-03-18T21:00:00+00:00", datetime(2026, 3, 18, 17, 0)),
    ],
)
def test_times_are_detroit_time(value, expected):
    response = HtmlResponse(
        url=element_url,
        body=(
            '<div class="fsEventDetails">'
            f'<time class="fsStartTime" datetime="{value}"></time></div>'
        ),
        encoding="utf-8",
    )
    assert spider._parse_time(response, "fsStartTime") == expected


def test_time_notes():
    assert item["time_notes"] == ""


def test_id():
    assert (
        item["id"]
        == "det_board_of_education/202611101730/x/dpscd_regular_board_meeting"
    )


def test_status():
    assert item["status"] == PASSED


def test_location():
    assert item["location"] == {
        "name": "Mumford High School",
        "address": "17525 Wyoming St Detroit, MI 48221",
    }


def test_location_from_description():
    assert location_item["location"] == {
        "name": "Golightly Career and Technical Center",
        "address": "900 Dickerson Ave, Detroit, MI 48215",
    }


def test_source():
    assert item["source"] == source


def test_links():
    # Only the BoardDocs agenda, not the Zoom and livestream links in the
    # description
    assert item["links"] == [
        {
            "title": "Agenda",
            "href": f"{boarddocs_url}/goto?open&id=DV6JZY4F3A1B",
        },
    ]


def test_no_agenda_without_boarddocs_meeting():
    # The community meeting isn't on BoardDocs
    assert [link["title"] for link in location_item["links"]] == []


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
    links = spider._boarddocs_links(title, start)
    if boarddocs_id is None:
        assert links == []
    else:
        assert links == [
            {"title": "Agenda", "href": f"{boarddocs_url}/goto?open&id={boarddocs_id}"}
        ]


def test_classification():
    assert item["classification"] == BOARD
    assert location_item["classification"] == FORUM


def test_all_day():
    assert item["all_day"] is False


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "Fisher Building, 12th Floor",
            {
                "name": "Fisher Building, 12th Floor",
                "address": "3011 W. Grand Blvd. Detroit, MI 48202",
            },
        ),
        (
            "Fisher Building, Lower Concourse Conference Room, 3011 W. Grand Blvd.Detroit, MI 48202",  # noqa
            {
                "name": "Fisher Building, Lower Concourse Conference Room",
                "address": "3011 W. Grand Blvd. Detroit, MI 48202",
            },
        ),
        (
            "King High School Auditorium\n3200 E. Lafayette\nDetroit, MI 48207",
            {
                "name": "King High School Auditorium",
                "address": "3200 E. Lafayette Detroit, MI 48207",
            },
        ),
    ],
)
def test_location_formats(text, expected):
    response = HtmlResponse(
        url=element_url,
        body=f'<div class="fsLocation">{text}</div>',
        encoding="utf-8",
    )
    assert spider._parse_location(response, "") == expected


def test_tentative_status():
    with freeze_time("2026-11-01"):
        meeting = next(spider.parse_detail(detail_response, source=source))
    assert meeting["status"] == TENTATIVE


def test_changed_calendar_page_is_reported(caplog):
    response = HtmlResponse(url=element_url, body=b"<html></html>", encoding="utf-8")
    assert list(spider.parse(response)) == []
    assert "No calendar found" in caplog.text


def test_changed_detail_page_is_reported(caplog):
    response = HtmlResponse(url=element_url, body=b"<html></html>", encoding="utf-8")
    assert list(spider.parse_detail(response)) == []
    assert "No meeting title or start found" in caplog.text


# The calendar in Firefox

challenge_page = "<html><title>Just a moment...</title></html>"


def fetched(response, status=200):
    """A call's result as fetch_pages_js returns it"""
    text = response.text if status == 200 else challenge_page
    return {"url": response.url, "status": status, "text": text}


def calendar_browser(titles, *evaluate_results):
    """A Firefox stand-in whose calendar page has these titles as Cloudflare's
    check runs, and returns these results from each fetch_pages_js call"""
    page = MagicMock()
    page.goto = AsyncMock(return_value=MagicMock(status=403))
    page.title = AsyncMock(side_effect=titles)
    page.context.cookies = AsyncMock(return_value=[{"name": "__cf_bm"}])
    page.wait_for_timeout = AsyncMock()
    page.evaluate = AsyncMock(side_effect=list(evaluate_results))
    browser = MagicMock()
    browser.new_page = AsyncMock(return_value=page)
    return browser, page


def test_calendar_in_firefox(caplog):
    caplog.set_level("INFO")
    calendar_spider = DetBoardOfEducationSpider()
    with freeze_time("2026-12-02"):
        months = list(calendar_spider._month_urls())
    # The first two months show the same events, as neighbouring months do on
    # the grid, and the rest are blocked
    month_results = [fetched(calendar_response)] * 2 + [
        fetched(HtmlResponse(url=url, body=b""), status=403) for url, _ in months[2:]
    ]
    event_results = [fetched(detail_response)] * 4
    browser, page = calendar_browser(
        [
            # The calendar page: Cloudflare's check, the page reloading, then the
            # calendar, and its title read again for the log
            "Just a moment...",
            PlaywrightError("reloading"),
            "Calendar | DPSCD",
            "Calendar | DPSCD",
            # The first month's data URL: no check, and no title
            "",
            "",
        ],
        month_results,
        event_results,
    )
    page.context.cookies.return_value = [{"name": "__cf_bm"}, {"name": "cf_clearance"}]
    with freeze_time("2026-12-02"):
        results = asyncio.run(calendar_spider._fetch_calendar(browser))

    # The calendar page, then the first month opened directly
    assert [c.args[0] for c in page.goto.await_args_list] == [
        calendar_spider.calendar_url,
        months[0][0],
    ]
    assert page.wait_for_timeout.await_count == 2
    assert (
        f"Firefox opened {calendar_spider.calendar_url}: first status 403, "
        "title 'Calendar | DPSCD', cf_clearance set, cookies __cf_bm, cf_clearance"
    ) in caplog.text
    month_call, event_call = page.evaluate.await_args_list
    assert month_call.args[1]["urls"] == [url for url, _ in months]
    assert month_call.args[1]["headers"] == {"X-Requested-With": "XMLHttpRequest"}
    # Each board event once, though it's in two months
    assert event_call.args[1]["urls"] == [r.url for r in detail_requests]
    assert results == [(result, months[0][1]) for result in event_results]
    assert calendar_spider._failed_requests == len(months) - 2


def test_calendar_challenge_not_passed(caplog):
    caplog.set_level("INFO")
    calendar_spider = DetBoardOfEducationSpider()
    browser, page = calendar_browser(None)
    page.title = AsyncMock(return_value="Just a moment...")
    assert asyncio.run(calendar_spider._fetch_calendar(browser)) is None
    assert page.wait_for_timeout.await_count == calendar_spider.challenge_wait_seconds
    page.evaluate.assert_not_awaited()
    # Stops at the calendar page, without opening the month
    page.goto.assert_awaited_once()
    assert "Cloudflare's check didn't pass in Firefox" in caplog.text
    assert "title 'Just a moment...', cf_clearance not set, cookies __cf_bm" in (
        caplog.text
    )


def test_month_challenge_not_passed(caplog):
    # The calendar page loads, but the month's data URL stays on the check, as
    # on the runner
    calendar_spider = DetBoardOfEducationSpider()
    browser, page = calendar_browser(
        ["Calendar | DPSCD", "Calendar | DPSCD"]
        + ["Just a moment..."] * (calendar_spider.challenge_wait_seconds + 1)
    )
    with freeze_time("2026-12-02"):
        month_url = next(calendar_spider._month_urls())[0]
        assert asyncio.run(calendar_spider._fetch_calendar(browser)) is None
    assert page.goto.await_count == 2
    page.evaluate.assert_not_awaited()
    assert f"didn't pass in Firefox within 30 seconds: {month_url}" in caplog.text


def test_calendar_page_failure(caplog):
    calendar_spider = DetBoardOfEducationSpider()
    browser, page = calendar_browser(None)
    page.goto = AsyncMock(side_effect=PlaywrightError("Timeout 30000ms exceeded"))
    assert asyncio.run(calendar_spider._fetch_calendar(browser)) is None
    assert "Couldn't load the calendar in Firefox" in caplog.text


def test_calendar_fetch_failure_fails_each_call():
    # The page closing while fetch_pages_js runs fails every call in it
    page = MagicMock()
    page.evaluate = AsyncMock(side_effect=PlaywrightError("Target closed"))
    urls = [r.url for r in detail_requests]
    results = asyncio.run(spider._fetch_pages(page, urls))
    assert [(r["url"], r["status"]) for r in results] == [(url, 0) for url in urls]


def test_meetings_from_firefox_calendar(caplog):
    # BoardDocs and the calendar both read in Firefox: meetings come straight
    # from the event details, with their agenda links, and no Scrapy requests
    browser_spider = DetBoardOfEducationSpider()
    calendar = [
        (fetched(detail_response), source),
        (fetched(location_detail_response, status=403), source),
    ]
    with freeze_time("2026-12-02"):
        output = load_with_browser(browser_spider, boarddocs_results, calendar)
    assert not any(isinstance(o, Request) for o in output)
    assert [dict(o) for o in output] == [dict(item)]
    assert isinstance(output[0], Meeting)
    assert output[0]["links"][0]["href"] == f"{boarddocs_url}/goto?open&id=DV6JZY4F3A1B"
    assert browser_spider._failed_requests == 1
    assert browser_spider._meetings_parsed == 1
    assert (
        f"Request in Firefox returned 403 with {len(challenge_page)} bytes: "
        f"{location_detail_response.url}"
    ) in caplog.text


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


def blocked_failure(request):
    """What Scrapy passes to the errback when Cloudflare answers 403"""
    response = Response(url=request.url, status=403, request=request)
    return Failure(HttpError(response, "Ignoring non-200 response"))


def close_spider(crawler, crawler_spider, reason="finished"):
    crawler.signals.send_catch_log(
        signal=signals.spider_closed, spider=crawler_spider, reason=reason
    )


def test_requests_have_errback():
    # A 403 skips the callback, so it's only seen through the errback
    for request in calendar_requests + detail_requests:
        assert request.errback == spider._handle_error


def test_blocked_calendar_is_reported(caplog):
    crawler, crawler_spider, errors = make_crawler_spider()
    with freeze_time("2026-12-02"):
        requests = list(crawler_spider._calendar_requests())
    # Every month blocked, so no meetings are ever requested
    for request in requests:
        request.errback(blocked_failure(request))
    close_spider(crawler, crawler_spider)

    assert f"Request returned 403: {requests[0].url}" in caplog.text
    assert len(errors) == 1
    error = errors[0].value
    assert isinstance(error, DetBoardOfEducationSourceError)
    assert str(error) == (
        f"det_board_of_education: {len(requests)} failed request(s); "
        "0 meetings parsed (finish_reason=finished, meetings=0)"
    )
    assert any(
        r.levelname == "ERROR" and "0 meetings parsed" in r.message
        for r in caplog.records
    )
    stat = "spider_exceptions/DetBoardOfEducationSourceError"
    assert crawler.stats.get_value(stat) == 1


def test_blocked_firefox_calendar_is_reported():
    # Calls blocked in Firefox are counted the same way
    crawler, crawler_spider, errors = make_crawler_spider()
    crawler_spider._browser_response(fetched(calendar_response, status=403))
    close_spider(crawler, crawler_spider)
    assert [str(e.value) for e in errors] == [
        "det_board_of_education: 1 failed request(s); 0 meetings parsed "
        "(finish_reason=finished, meetings=0)"
    ]


def test_some_blocked_requests_are_reported():
    # Meetings were found, but a blocked month means some are missing
    crawler, crawler_spider, errors = make_crawler_spider()
    list(crawler_spider.parse_detail(detail_response, source=source))
    crawler_spider._handle_error(blocked_failure(calendar_requests[0]))
    close_spider(crawler, crawler_spider)
    assert [str(e.value) for e in errors] == [
        "det_board_of_education: 1 failed request(s) "
        "(finish_reason=finished, meetings=1)"
    ]


def test_timed_out_request_is_reported(caplog):
    crawler, crawler_spider, errors = make_crawler_spider()
    failure = Failure(TimeoutError())
    failure.request = calendar_requests[0]
    crawler_spider._handle_error(failure)
    close_spider(crawler, crawler_spider)
    assert "Request failed: TimeoutError" in caplog.text
    assert len(errors) == 1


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
    list(crawler_spider.parse_detail(detail_response, source=source))
    close_spider(crawler, crawler_spider)
    assert errors == []


def test_stopped_run_without_failures_is_not_reported():
    # A run stopped on purpose (closespider, Ctrl-C) isn't a source problem
    crawler, crawler_spider, errors = make_crawler_spider()
    close_spider(crawler, crawler_spider, reason="shutdown")
    assert errors == []
