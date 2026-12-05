"""The 🖼 Images tab: its sources (faked servers), licences, thumbnails, the grid and using an image."""

import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from lectern import graphics, images, imagesources, imageview, notebook, paths, social, sources, starts
from lectern.images import FREE, RESERVED, RESTRICTED, UNKNOWN, ImageResult


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """No pauses between requests, and nothing remembered from another test."""
    monkeypatch.setattr(social, "pace", lambda host, tick=None, gap=1.0: None)
    social.clear_cache()
    imagesources._modified.clear()


def serve(routes: dict, seen: list | None = None):
    """A client whose server answers by the request's path (first match wins)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        for part, answer in routes.items():
            if part in str(request.url):
                if callable(answer):
                    return answer(request)
                if isinstance(answer, httpx.Response):
                    return answer
                if isinstance(answer, (bytes, str)):
                    return httpx.Response(200, content=answer if isinstance(answer, bytes) else answer.encode())
                return httpx.Response(200, json=answer)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def png(path: Path, size=(64, 48), colour=(200, 40, 40)) -> Path:
    Image.new("RGB", size, colour).save(path)
    return path


# -- licences ----------------------------------------------------------------------


@pytest.mark.parametrize("name, url, status", [
    ("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0", FREE),
    ("CC0 1.0", "", FREE),
    ("Public domain", "", FREE),
    ("Public Domain Mark", "https://creativecommons.org/publicdomain/mark/1.0/", FREE),
    ("CC BY-NC-SA 2.0", "https://creativecommons.org/licenses/by-nc-sa/2.0/", RESTRICTED),
    ("CC BY-ND 4.0", "", RESTRICTED),
    ("Unsplash License", "https://unsplash.com/license", RESTRICTED),
    ("© 2024 someone, all rights reserved", "", RESERVED),
    ("", "", UNKNOWN),
    ("some statement", "", UNKNOWN),
])
def test_licences_are_sorted_by_how_free_they_are(name, url, status):
    assert images.licence_status(name, url) == status


def test_licence_names_from_their_addresses():
    assert images.licence_from_url("http://creativecommons.org/licenses/by-sa/3.0/") == "CC BY-SA 3.0"
    assert images.licence_from_url("http://creativecommons.org/publicdomain/zero/1.0/") == "CC0 1.0"
    assert images.licence_from_url("http://rightsstatements.org/vocab/InC/1.0/") == "In copyright"
    assert images.licence_from_url("https://example.org/") == ""


def test_every_result_is_marked_and_attributed():
    free = ImageResult("commons", "File:A.jpg", "A lighthouse", creator="Ann", page_url="https://c.org/A",
                       licence="CC BY 4.0", licence_url="https://creativecommons.org/licenses/by/4.0", status=FREE)
    fan = ImageResult("danbooru", "1", "frieren", creator="takiren", page_url="https://d.org/1", status=RESERVED)
    unknown = ImageResult("braveimages", "u", "A web picture", status=UNKNOWN)
    assert images.mark(free)[0] == "✓" and "CC BY 4.0" in images.mark(free)[1]
    assert images.mark(fan) == ("©", "© takiren, all rights reserved", "bold red")
    assert "unknown" in images.mark(unknown)[1] and "all rights reserved" in images.mark(unknown)[1]
    line = images.attribution(free)
    assert line.startswith("“A lighthouse” by Ann, Wikimedia Commons. CC BY 4.0 (https://creativecommons.org/licenses/by/4.0)")
    assert line.endswith("https://c.org/A")
    assert "© takiren, all rights reserved" in images.attribution(fan) and "https://d.org/1" in images.attribution(fan)


def test_a_result_travels_as_a_book_and_comes_back():
    result = ImageResult("met", "436524", "Sunflowers", creator="Vincent van Gogh", page_url="https://met/436524",
                         image_url="https://img/full.jpg", thumb_url="https://img/small.jpg", width=10, height=20,
                         licence="Public domain (CC0)", status=FREE, description="Oil on canvas")
    book = images.to_book(result)
    assert book.source == "met" and book.title == "Sunflowers" and book.authors == "Vincent van Gogh"
    assert images.result_of(book) == result
    assert book.url == "https://met/436524"
    assert images.result_of(sources.make_book("hn", "1", "not an image")) is None
    # kept on disk with a start page, it is still an image
    path = starts._cache_file("met", [], "en")
    starts._save(path, starts.Start([book], {book.id: "highlight"}))
    assert images.result_of(starts._load(path).books[0]) == result


def test_addresses_lose_their_tracking():
    assert images.clean_url("https://upload.wikimedia.org/a.jpg?utm_source=x&utm_campaign=y") == "https://upload.wikimedia.org/a.jpg"
    assert images.clean_url("//example.org/b.png?w=2") == "https://example.org/b.png?w=2"
    assert images.clean_url("javascript:alert(1)") == ""


# -- the sources, with their servers faked --------------------------------------------

COMMONS_PAGE = {
    "pageid": 1, "ns": 6, "title": "File:Osmussaar. Lighthouse..jpg", "index": 1,
    "imageinfo": [{
        "width": 3746, "height": 2487, "mime": "image/jpeg",
        "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/0/0d/O.jpg/330px-O.jpg?utm_source=commons.wikimedia.org",
        "url": "https://upload.wikimedia.org/wikipedia/commons/0/0d/O.jpg?utm_source=commons.wikimedia.org",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:O.jpg",
        "extmetadata": {
            "ObjectName": {"value": "Osmussaar. Lighthouse."},
            "ImageDescription": {"value": "A <b>photo</b> of a lighthouse"},
            "DateTimeOriginal": {"value": "2015-05-09 21:33:50"},
            "Artist": {"value": "<a href=\"//commons.wikimedia.org/wiki/User:A\">Aleksandr A.</a>"},
            "LicenseShortName": {"value": "CC BY-SA 3.0 ee"},
            "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/3.0/ee/deed.en"},
        },
    }],
}
PDF_PAGE = {"title": "File:Book.pdf", "index": 2, "imageinfo": [{"mime": "application/pdf", "url": "https://x/Book.pdf"}]}


def test_commons_search_keeps_pictures_with_their_licence():
    seen = []
    with serve({"commons.wikimedia.org/w/api.php": {"query": {"pages": [PDF_PAGE, COMMONS_PAGE]}}}, seen) as http:
        found = imagesources.commons_search(http, "lighthouse")
    assert len(found) == 1
    result = found[0]
    assert result.title == "Osmussaar. Lighthouse." and result.creator == "Aleksandr A."
    assert result.licence == "CC BY-SA 3.0 ee" and result.status == FREE
    assert result.image_url == "https://upload.wikimedia.org/wikipedia/commons/0/0d/O.jpg"
    assert "utm_" not in result.thumb_url and "/1280px-" in result.view_url
    assert result.description == "A photo of a lighthouse" and result.date == "2015-05-09"
    params = seen[0].url.params
    assert params["generator"] == "search" and params["gsrnamespace"] == "6" and "extmetadata" in params["iiprop"]


def test_commons_start_page_is_the_picture_of_the_day_then_featured_pictures():
    feed = {"image": {
        "title": "File:Norderney.jpg", "file_page": "https://commons.wikimedia.org/wiki/File:Norderney.jpg",
        "thumbnail": {"source": "https://upload.wikimedia.org/x/thumb/N.jpg/960px-N.jpg", "width": 640, "height": 360},
        "image": {"source": "https://upload.wikimedia.org/x/N.jpg", "width": 6386, "height": 3592},
        "artist": {"text": "Dietmar Rabich"}, "license": {"type": "CC BY-SA 4.0", "url": "https://creativecommons.org/licenses/by-sa/4.0"},
        "description": {"text": "Buoy tender"},
    }}
    with serve({"api/rest_v1/feed/featured": feed, "commons.wikimedia.org/w/api.php": {"query": {"pages": [COMMONS_PAGE]}}}) as http:
        found = imagesources.commons_featured(http)
    assert [r.title for r in found] == ["Norderney", "Osmussaar. Lighthouse."]
    assert found[0].credit == "Picture of the Day" and found[0].status == FREE and "/330px-" in found[0].thumb_url


def test_openverse_marks_non_commercial_licences():
    data = {"results": [
        {"id": "ca2f", "title": "Breakwater", "foreign_landing_url": "https://flickr.com/p/1", "url": "https://live.staticflickr.com/1_b.jpg",
         "creator": "P", "license": "by-nc-sa", "license_version": "2.0", "license_url": "https://creativecommons.org/licenses/by-nc-sa/2.0/",
         "source": "flickr", "width": 1024, "height": 683, "thumbnail": "https://api.openverse.org/v1/images/ca2f/thumb/", "mature": False},
        {"id": "pd", "title": "Old map", "url": "https://x/map.jpg", "license": "pdm", "thumbnail": "https://t/pd", "mature": False},
        {"id": "m", "title": "hidden", "url": "https://x/m.jpg", "license": "by", "mature": True},
    ]}
    with serve({"api.openverse.org/v1/images/": data}) as http:
        found = imagesources.openverse_search(http, "lighthouse")
    assert [(r.key, r.licence, r.status) for r in found] == [("ca2f", "CC BY-NC-SA 2.0", RESTRICTED), ("pd", "Public Domain Mark", FREE)]
    assert found[0].credit == "via flickr"


NASA_ITEM = {
    "data": [{"center": "JPL", "date_created": "2011-08-10T21:00:09Z", "description": "The Dumbbell nebula", "media_type": "image",
              "nasa_id": "PIA14417", "secondary_creator": "NASA/JPL-Caltech", "title": "Weighing in on the Dumbbell Nebula"}],
    "links": [
        {"href": "https://images-assets.nasa.gov/image/PIA14417/PIA14417~medium.jpg", "rel": "alternate"},
        {"href": "https://images-assets.nasa.gov/image/PIA14417/PIA14417~thumb.jpg", "rel": "preview"},
        {"href": "https://images-assets.nasa.gov/image/PIA14417/PIA14417~orig.jpg", "rel": "canonical", "width": 2800, "height": 1400},
    ],
}


def test_nasa_search_and_recent_images():
    video = {"data": [{"media_type": "video", "nasa_id": "v1", "title": "a video"}], "links": []}
    seen = []
    with serve({"images-api.nasa.gov/search": {"collection": {"items": [NASA_ITEM]}},
                "recent.json": {"collection": {"items": [video, NASA_ITEM]}}}, seen) as http:
        found = imagesources.nasa_search(http, "nebula")
        recent = imagesources.nasa_recent(http)
    assert seen[0].url.params["media_type"] == "image"
    result = found[0]
    assert result.title == "Weighing in on the Dumbbell Nebula" and result.creator == "NASA/JPL-Caltech"
    assert result.image_url.endswith("~orig.jpg") and result.thumb_url.endswith("~thumb.jpg") and result.view_url.endswith("~medium.jpg")
    assert result.page_url == "https://images.nasa.gov/details/PIA14417" and result.status == FREE and (result.width, result.height) == (2800, 1400)
    assert [r.key for r in recent] == ["PIA14417"]  # the video is left out


def test_the_met_keeps_only_public_domain_images():
    objects = {
        "/objects/436524": {"objectID": 436524, "isPublicDomain": True, "primaryImage": "https://images.metmuseum.org/o/DP.jpg",
                            "primaryImageSmall": "https://images.metmuseum.org/w/DP.jpg", "title": "Sunflowers",
                            "artistDisplayName": "Vincent van Gogh", "objectDate": "1887",
                            "objectURL": "https://www.metmuseum.org/art/collection/search/436524", "creditLine": "Rogers Fund, 1949"},
        "/objects/480725": {"objectID": 480725, "isPublicDomain": False, "primaryImage": "", "title": "Large Sunflowers"},
    }
    seen = []
    routes = {"v1.1/search": {"total": 2, "objectIDs": [436524, 480725]}, **objects}
    with serve(routes, seen) as http:
        found = imagesources.met_search(http, "sunflowers")
    assert [(r.title, r.creator, r.status) for r in found] == [("Sunflowers", "Vincent van Gogh", FREE)]
    assert found[0].licence == "Public domain (CC0)" and found[0].credit == "Rogers Fund, 1949"
    search = next(r for r in seen if "v1.1/search" in str(r.url))
    assert search.url.params["hasImages"] == "true" and search.url.params["isPublicDomain"] == "true"


def test_cleveland_open_access_is_cc0_only():
    data = {"info": {"total": 2}, "data": [
        {"id": 173965, "title": "Lighthouse Village", "creators": [{"description": "Edward Hopper (American, 1882–1967)"}],
         "creation_date": "1929", "share_license_status": "CC0", "url": "https://clevelandart.org/art/1930.851",
         "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/1930.851_web.jpg", "width": "900", "height": "582"},
                    "print": {"url": "https://openaccess-cdn.clevelandart.org/1930.851_print.jpg", "width": "3400", "height": "2198"}}},
        {"id": 2, "title": "Not free", "share_license_status": "Copyrighted", "images": {"web": {"url": "https://x/2.jpg"}}},
    ]}
    seen = []
    with serve({"openaccess-api.clevelandart.org": data}, seen) as http:
        found = imagesources.cleveland_search(http, "lighthouse")
    assert [(r.title, r.creator) for r in found] == [("Lighthouse Village", "Edward Hopper (American, 1882–1967)")]
    assert found[0].image_url.endswith("_print.jpg") and found[0].thumb_url.endswith("_web.jpg") and found[0].width == 3400
    assert seen[0].url.params["cc0"] == "1"


def test_smithsonian_uses_the_demo_key_and_cc0_media():
    row = {"id": "ld1", "title": "Ruins of the Charleston Lighthouse", "content": {
        "descriptiveNonRepeating": {
            "record_link": "https://americanart.si.edu/artwork/34214", "data_source": "Smithsonian American Art Museum",
            "online_media": {"media": [{"type": "Images", "usage": {"access": "CC0"}, "width": 6400, "height": 4459,
                                        "content": "https://ids.si.edu/ids/deliveryService?id=SAAM-1",
                                        "resources": [{"label": "High-resolution JPEG", "url": "https://ids.si.edu/ids/download?id=SAAM-1.jpg"}]}]}},
        "freetext": {"name": [{"label": "Artist", "content": "J. R. Foster"}], "date": [{"content": "ca. 1865"}]},
    }}
    no_media = {"id": "x", "title": "No picture", "content": {"descriptiveNonRepeating": {}}}
    seen = []
    with serve({"api.si.edu": {"response": {"rows": [no_media, row]}}}, seen) as http:
        found = imagesources.smithsonian_search(http, "lighthouse")
    assert seen[0].url.params["api_key"] == "DEMO_KEY"
    assert [(r.title, r.creator, r.status) for r in found] == [("Ruins of the Charleston Lighthouse", "J. R. Foster", FREE)]
    assert found[0].thumb_url.endswith("&max=300") and found[0].image_url.endswith("SAAM-1.jpg")


def test_europeana_open_reuse_only():
    data = {"success": True, "items": [{
        "id": "/2058701/File_Flottsund", "title": ["Flottsund lighthouse"], "dcCreator": ["Irishjames"],
        "edmPreview": ["https://api.europeana.eu/thumbnail/v2/url.json?uri=x"], "edmIsShownBy": ["https://upload.wikimedia.org/F.jpg"],
        "rights": ["http://creativecommons.org/licenses/by-sa/3.0/"], "dataProvider": ["Wikimedia Commons Community"],
        "guid": "https://www.europeana.eu/item/2058701/File_Flottsund?utm_source=api&utm_medium=api", "year": ["2011"],
    }]}
    seen = []
    with serve({"api.europeana.eu": data}, seen) as http:
        found = imagesources.europeana_search(http, "lighthouse")
    params = seen[0].url.params
    assert params["wskey"] == "api2demo" and params["reusability"] == "open" and params["qf"] == "TYPE:IMAGE"
    assert found[0].licence == "CC BY-SA 3.0" and found[0].status == FREE
    assert found[0].page_url == "https://www.europeana.eu/item/2058701/File_Flottsund"


def test_internet_archive_images_and_their_largest_file():
    docs = {"response": {"docs": [
        {"identifier": "fort-point", "title": "Fort Point Light", "creator": "Someone", "licenseurl": "https://creativecommons.org/licenses/by-nc-nd/4.0/"},
        {"identifier": "mine", "title": "Mine", "creator": "© 2026 Somebody. All rights reserved."},
    ]}}
    files = {"result": [
        {"name": "small.jpg", "format": "JPEG", "size": "100"}, {"name": "big one.jpg", "format": "JPEG", "size": "9000"},
        {"name": "x_thumb.jpg", "format": "JPEG Thumb", "size": "50"},
    ]}
    seen = []
    with serve({"advancedsearch.php": docs, "/metadata/fort-point/files": files}, seen) as http:
        found = imagesources.archive_search(http, "lighthouse")
        resolved = imagesources.archive_resolve(http, found[0])
    assert "mediatype:image" in seen[0].url.params["q"]
    assert [(r.key, r.status) for r in found] == [("fort-point", RESTRICTED), ("mine", RESERVED)]
    assert found[0].image_url == "" and found[0].thumb_url == "https://archive.org/services/img/fort-point"
    assert resolved.image_url == "https://archive.org/download/fort-point/big%20one.jpg"


# -- 4chan: worksafe boards only -----------------------------------------------------------

BOARDS = {"boards": [
    {"board": "p", "title": "Photography", "ws_board": 1}, {"board": "ic", "title": "Artwork/Critique", "ws_board": 0},
    {"board": "w", "title": "Anime/Wallpapers", "ws_board": 1},
]}
CATALOG = [{"page": 1, "threads": [
    {"no": 10, "sticky": 1, "sub": "Welcome", "tim": 100, "ext": ".jpg", "w": 10, "h": 10},
    {"no": 11, "sub": "Lighthouse thread", "com": "post your <b>lighthouses</b>", "tim": 111, "ext": ".png", "w": 988, "h": 608,
     "time": 1796305547, "name": "Anonymous",
     "last_replies": [{"no": 12, "com": "a lighthouse at dusk", "tim": 122, "ext": ".jpg", "w": 800, "h": 600},
                      {"no": 13, "com": "a webm", "tim": 133, "ext": ".webm"}]},
    {"no": 14, "com": "cameras", "tim": 144, "ext": ".jpg"},
]}]


def test_4chan_lists_only_worksafe_boards_and_matches_words(monkeypatch):
    monkeypatch.setattr(images, "settings", images.Settings(boards=("p", "ic")))
    seen = []
    with serve({"boards.json": BOARDS, "/p/catalog.json": CATALOG, "/ic/": CATALOG}, seen) as http:
        found = imagesources.chan_search(http, "lighthouse")
        threads = imagesources.chan_search(http, "")
    assert not any("/ic/" in str(r.url) for r in seen)  # never asked for
    assert [r.key for r in found] == ["p/11", "p/12"]
    result = found[0]
    assert result.title == "Lighthouse thread" and result.status == RESERVED and "all rights reserved" in images.mark(result)[1]
    assert result.thumb_url == "https://i.4cdn.org/p/111s.jpg" and result.image_url == "https://i.4cdn.org/p/111.png"
    assert result.page_url == "https://boards.4chan.org/p/thread/11#p11"
    assert found[1].page_url == "https://boards.4chan.org/p/thread/11#p12"
    assert [r.key for r in threads] == ["p/11", "p/14"]  # first posts only, without the sticky


def test_4chan_asks_with_if_modified_since_and_survives_a_gone_board():
    answers = iter([httpx.Response(200, json=CATALOG, headers={"Last-Modified": "Sat, 05 Dec 2026 17:09:39 GMT"}), httpx.Response(304)])
    seen = []
    with serve({"/p/catalog.json": lambda request: next(answers), "/gone/": httpx.Response(404)}, seen) as http:
        first = imagesources.chan_get(http, "https://a.4cdn.org/p/catalog.json")
        again = imagesources.chan_get(http, "https://a.4cdn.org/p/catalog.json")
        gone = imagesources.chan_get(http, "https://a.4cdn.org/gone/thread/1.json")
    assert first == again == CATALOG and gone is None
    assert seen[1].headers["If-Modified-Since"] == "Sat, 05 Dec 2026 17:09:39 GMT"


# -- fan art: DeviantArt, Danbooru, Safebooru ------------------------------------------------------

DEVIANT_RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
<item><title>Coastal Lighthouse</title><link>https://www.deviantart.com/someone/art/Coastal-Lighthouse-1416583272</link>
<media:rating>nonadult</media:rating><media:credit role="author">Someone</media:credit>
<media:credit role="author">https://a.deviantart.net/avatars/s.jpg</media:credit>
<media:copyright>Copyright 2026 Someone</media:copyright>
<media:thumbnail url="https://img/150.jpg" width="150" height="84"/><media:thumbnail url="https://img/300.jpg" width="300" height="168"/>
<media:content url="https://img/pre.jpg" width="1195" height="669" medium="image"/></item>
<item><title>Adult</title><link>https://www.deviantart.com/x/art/Adult-2</link><media:rating>adult</media:rating>
<media:content url="https://img/a.jpg" medium="image"/></item>
<item><title>No rating</title><link>https://www.deviantart.com/x/art/None-3</link><media:content url="https://img/n.jpg" medium="image"/></item>
</channel></rss>"""


def test_deviantart_rss_keeps_non_adult_art_and_marks_it_reserved():
    seen = []
    with serve({"backend.deviantart.com/rss.xml": DEVIANT_RSS}, seen) as http:
        found = imagesources.deviantart_search(http, "lighthouse")
    assert [r.title for r in found] == ["Coastal Lighthouse"]
    result = found[0]
    assert result.creator == "Someone" and result.status == RESERVED and result.thumb_url == "https://img/300.jpg"
    assert result.key == "1416583272" and seen[0].url.params["q"] == "lighthouse"


def test_deviantart_api_with_keys_asks_without_mature_content(monkeypatch):
    monkeypatch.setattr(images, "get_key", lambda source: "id:secret" if source == "deviantart" else None)
    monkeypatch.setattr(imagesources, "_token", {})
    seen = []
    api = {"results": [
        {"deviationid": "d1", "title": "Moon", "url": "https://www.deviantart.com/a/art/Moon-1", "author": {"username": "a"},
         "content": {"src": "https://img/moon.jpg", "width": 900, "height": 600}, "thumbs": [{"src": "https://img/t.jpg"}], "is_mature": False},
        {"deviationid": "d2", "title": "Mature", "content": {"src": "https://img/m.jpg"}, "is_mature": True},
    ]}
    with serve({"oauth2/token": {"access_token": "T", "expires_in": 3600}, "browse/newest": api}, seen) as http:
        found = imagesources.deviantart_search(http, "moon")
    assert [r.key for r in found] == ["d1"] and found[0].status == RESERVED
    browse = seen[-1]
    assert browse.url.params["mature_content"] == "false" and browse.headers["Authorization"] == "Bearer T"


def test_danbooru_and_safebooru_are_general_only_in_the_query_and_the_results():
    danbooru = [
        {"id": 1, "rating": "g", "file_url": "https://cdn.donmai.us/original/a.jpg", "large_file_url": "https://cdn.donmai.us/sample/a.jpg",
         "preview_file_url": "https://cdn.donmai.us/180x180/a.jpg", "file_ext": "jpg", "tag_string": "lighthouse 1girl",
         "tag_string_artist": "takiren", "tag_string_character": "frieren", "tag_string_copyright": "sousou_no_frieren",
         "source": "https://x.com/a/status/1", "image_width": 3072, "image_height": 4096},
        {"id": 2, "rating": "s", "file_url": "https://cdn.donmai.us/original/b.jpg", "file_ext": "jpg", "tag_string": ""},
        {"id": 3, "rating": "g", "file_url": "https://cdn.donmai.us/original/c.jpg", "file_ext": "jpg", "tag_string": "swimsuit"},
    ]
    safebooru = [
        {"id": 7, "rating": "general", "file_url": "https://safebooru.org/images/1/a.jpg", "preview_url": "https://safebooru.org/thumbnails/1/a.jpg",
         "tags": "lighthouse ocean scenery", "width": 100, "height": 50},
        {"id": 8, "rating": "questionable", "file_url": "https://safebooru.org/images/1/b.jpg", "tags": "x"},
    ]
    seen = []
    with serve({"danbooru.donmai.us/posts.json": danbooru, "safebooru.org/index.php": safebooru}, seen) as http:
        dan = imagesources.danbooru_search(http, "light house")
        safe = imagesources.safebooru_search(http, "lighthouse rating:explicit")
    assert seen[0].url.params["tags"] == "light_house rating:general"
    assert seen[1].url.params["tags"] == "lighthouse rating:general"  # a rating typed in is dropped
    assert [(r.key, r.title, r.creator, r.status) for r in dan] == [("1", "frieren (sousou no frieren)", "takiren", RESERVED)]
    assert dan[0].credit == "original: https://x.com/a/status/1"
    assert [r.key for r in safe] == ["7"] and safe[0].status == RESERVED


def test_safebooru_answers_nothing_with_an_empty_body():
    with serve({"safebooru.org": b""}) as http:
        assert imagesources.safebooru_search(http, "nothing") == []


# -- with keys of the reader's -----------------------------------------------------------------------


def test_keyed_sources_send_their_key_and_are_off_without_one(monkeypatch):
    assert images.usable(("commons", "unsplash", "pexels", "flickr", "braveimages")) == ("commons",)
    keys = {"unsplash": "U", "pexels": "P", "flickr": "F", "braveimages": "B"}
    monkeypatch.setattr(images, "get_key", keys.get)
    monkeypatch.setattr(images, "settings", images.Settings(keyed=frozenset(keys)))
    assert images.usable(("commons", "unsplash", "pexels")) == ("commons", "unsplash", "pexels")
    routes = {
        "api.unsplash.com/search/photos": {"results": [{"id": "u1", "description": "Sea", "user": {"name": "Ann"},
                                                         "links": {"html": "https://unsplash.com/photos/u1", "download_location": "https://api.unsplash.com/photos/u1/download"},
                                                         "urls": {"full": "https://u/full.jpg", "regular": "https://u/r.jpg", "small": "https://u/s.jpg"}}]},
        "api.pexels.com": {"photos": [{"id": 5, "alt": "Hill", "photographer": "Bo", "url": "https://www.pexels.com/photo/5/",
                                       "src": {"original": "https://p/o.jpg", "large2x": "https://p/l.jpg", "medium": "https://p/m.jpg"}}]},
        "api.flickr.com": {"photos": {"photo": [{"id": "9", "owner": "o@N", "title": "Ship", "ownername": "Museum",
                                                 "url_q": "https://f/q.jpg", "url_o": "https://f/o.jpg"}]}},
        "api.search.brave.com": {"results": [{"title": "Web pic", "url": "https://site/page", "source": "site",
                                              "thumbnail": {"src": "https://b/t.jpg"}, "properties": {"url": "https://site/pic.jpg"}}]},
    }
    seen = []
    with serve(routes, seen) as http:
        unsplash = imagesources.unsplash_search(http, "sea")
        pexels = imagesources.pexels_search(http, "hill")
        flickr = imagesources.flickr_search(http, "ship")
        brave = imagesources.brave_search(http, "pic")
    assert seen[0].headers["Authorization"] == "Client-ID U" and seen[1].headers["Authorization"] == "P"
    assert seen[2].url.params["api_key"] == "F" and seen[2].url.params["is_commons"] == "true"
    assert seen[3].headers["X-Subscription-Token"] == "B" and seen[3].url.params["safesearch"] == "strict"
    assert (unsplash[0].status, pexels[0].status, flickr[0].status, brave[0].status) == (RESTRICTED, RESTRICTED, FREE, UNKNOWN)
    assert unsplash[0].extra == "https://api.unsplash.com/photos/u1/download"
    assert flickr[0].page_url == "https://www.flickr.com/photos/o%40N/9"


def test_switched_off_sources_are_not_searched(monkeypatch):
    monkeypatch.setattr(images, "settings", images.Settings(off=frozenset({"openverse"})))
    assert images.usable(("commons", "openverse", "hn")) == ("commons", "hn")
    assert images.search("openverse", "anything") == []
    meta = {}
    images.save_settings(meta.__setitem__, {"openverse", "nonsense"}, ("p", "w"))
    assert meta == {images.OFF_KEY: "openverse", images.BOARDS_KEY: "p w"}
    assert images.configure(lambda key, default="": meta.get(key, default)).off == {"openverse"}
    assert images.parse_boards("/p/, w  ../etc") == ("p", "w")


def test_images_search_through_sources_and_net_client(monkeypatch):
    from lectern import net

    monkeypatch.setattr(net, "client", lambda: serve({"commons.wikimedia.org/w/api.php": {"query": {"pages": [COMMONS_PAGE]}}}))
    books = sources.search("commons", "lighthouse")
    assert [b.title for b in books] == ["Osmussaar. Lighthouse."] and images.result_of(books[0]).status == FREE


# -- thumbnails on disk ---------------------------------------------------------------------------------


def test_thumbnails_are_kept_and_the_least_used_go_first(tmp_path, monkeypatch):
    import os

    from lectern import net

    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    data = (tmp_path / "x.png")
    png(data)
    calls = []

    def answer(request):
        calls.append(request)
        return httpx.Response(200, content=data.read_bytes(), headers={"content-type": "image/png"})

    monkeypatch.setattr(net, "client", lambda: serve({"thumbs.example": answer}))
    result = ImageResult("commons", "k", "t", thumb_url="https://thumbs.example/a")
    first = images.thumbnail(result)
    assert first.exists() and first.parent == tmp_path / "thumbs" and first.suffix == ".png"
    assert images.thumbnail(result) == first and len(calls) == 1  # from the disk the second time
    old, new = images.thumbs_dir() / "old.jpg", images.thumbs_dir() / "new.jpg"
    old.write_bytes(b"x" * 600)
    new.write_bytes(b"x" * 600)
    os.utime(old, (1, 1))
    os.utime(first, (2, 2))
    assert images.prune_thumbs(limit=1000) >= 1
    assert new.exists() and not old.exists()


# -- using an image: the vault, the notebook, references.bib ---------------------------------------------


def test_the_attachment_folder_follows_obsidian(tmp_path):
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    note = vault / "Notebook" / "Hole" / "Note.md"
    assert images.attachment_folder(vault) == vault / "Attachments"
    settings = vault / ".obsidian" / "app.json"
    settings.write_text(json.dumps({"attachmentFolderPath": "assets/img"}))
    assert images.attachment_folder(vault) == (vault / "assets" / "img").resolve()
    settings.write_text(json.dumps({"attachmentFolderPath": "/"}))
    assert images.attachment_folder(vault) == vault
    settings.write_text(json.dumps({"attachmentFolderPath": "./pics"}))
    assert images.attachment_folder(vault, note) == note.parent / "pics"
    settings.write_text(json.dumps({"attachmentFolderPath": "../outside"}))
    assert images.attachment_folder(vault) == vault / "Attachments"


def test_saving_an_image_into_a_folder_and_its_lines_for_a_note(tmp_path, monkeypatch):
    picture = png(tmp_path / "download.png")
    monkeypatch.setattr(imageview, "fetch", lambda url, tick=None: picture)
    result = ImageResult("met", "436524", "Sunflowers: study/1", creator="Vincent van Gogh", image_url="https://img/full.png",
                         page_url="https://met/436524", licence="Public domain (CC0)", status=FREE)
    saved = images.save(result, tmp_path / "vault" / "Attachments")
    assert saved.parent == tmp_path / "vault" / "Attachments" and saved.name.startswith("Sunflowers study1 (met ")
    assert images.save(result, tmp_path / "vault" / "Attachments") == saved  # the same image once
    lines = images.note_lines(result, saved.name)
    assert lines[1] == f"![[{saved.name}]]" and "Vincent van Gogh" in lines[2] and len(lines) == 3
    reserved = ImageResult("danbooru", "1", "frieren", creator="takiren", status=RESERVED)
    assert images.note_lines(reserved, "f.jpg")[-1] == "*© takiren, all rights reserved*"


def test_an_image_as_a_reference(tmp_path):
    from lectern import citation

    result = ImageResult("nasa", "PIA1", "Dumbbell Nebula", creator="NASA/JPL", page_url="https://images.nasa.gov/details/PIA1",
                         date="2011-08-10", licence="NASA media", status=FREE)
    entry = citation.bibtex(images.reference(result, "2026-12-05"))
    assert entry.startswith("@misc{") and "Dumbbell Nebula" in entry and "year = {2011}" in entry
    assert "howpublished = {NASA Images}" in entry and "url = {https://images.nasa.gov/details/PIA1}" in entry
    key, new = notebook.add_reference(tmp_path, images.reference(result))
    assert new and key in (tmp_path / "references.bib").read_text()
    assert notebook.add_reference(tmp_path, images.reference(result)) == (key, False)


# -- the grid, in the app -----------------------------------------------------------------------------


def results(count: int) -> list:
    return [images.to_book(ImageResult(
        "commons" if i % 2 else "nasa", f"k{i}", f"Picture {i}", creator=f"Artist {i}", thumb_url=f"https://thumbs.example/{i}",
        image_url=f"https://img.example/{i}.png", page_url=f"https://page.example/{i}",
        licence="CC BY 4.0" if i % 3 else "", status=FREE if i % 3 else UNKNOWN,
    )) for i in range(count)]


@pytest.fixture
def image_app(catalog, tmp_path, monkeypatch):
    from lectern.app import LecternApp
    from lectern.ui import tabs

    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    found = results(30)
    monkeypatch.setattr(starts, "cached_page", lambda source, *a, **k: starts.Start([b for b in found if b.source == source]))
    def thumbnail(result, tick=None, http=None):  # a picture of its own for each
        number = int(result.key[1:])
        path = tmp_path / f"thumb{number}.png"
        return path if path.exists() else png(path, (80, 60), (30, 90, (number * 8) % 255))

    monkeypatch.setattr(images, "thumbnail", thumbnail)
    app = LecternApp(db_path=tmp_path / "catalog.db")
    app.catalog.set_meta(tabs.LAST_KEY, "images")
    return app


async def _settle(pilot, grid, wanted: int = 1):
    for _ in range(60):
        await pilot.pause(0.05)
        if len(grid.thumbs) >= wanted and not grid._loading:
            return
    raise AssertionError("the thumbnails did not load")


async def test_the_grid_in_half_blocks_outside_kitty(image_app, monkeypatch):
    from lectern.app import BookList, MainScreen, PreviewPane
    from lectern.imagegrid import ImageGrid

    monkeypatch.setattr(graphics, "supported", lambda: False)
    async with image_app.run_test(size=(120, 40)) as pilot:
        main = image_app.screen
        assert isinstance(main, MainScreen) and main.source == "images" and main.has_class("image-tab")
        grid = main.query_one(ImageGrid)
        await _settle(pilot, grid, 4)
        assert grid.has_focus and not main.query_one(BookList).display and grid.display
        assert len(grid.books) == 30 and grid.thumbs
        thumb = next(iter(grid.thumbs.values()))
        assert thumb.rows and thumb.picture is None
        lines = "".join(segment.text for y in range(grid.size.height) for segment in grid.render_line(y))
        assert "▀" in lines and "Picture 0" in lines and graphics.PLACEHOLDER not in lines
        columns = grid.columns
        assert columns >= 2
        await pilot.press("l")
        assert grid.cursor == 1 and main.current_book() == grid.books[1]
        await pilot.press("j")
        assert grid.cursor == 1 + columns
        await pilot.press("h", "k")
        assert grid.cursor == 0
        await pilot.press("G")
        assert grid.cursor == 29 and grid.top > 0
        await pilot.press("g")
        assert grid.cursor == 0 and grid.top == 0
        first = grid.books[0]
        await pilot.pause(0.6)
        pane = main.query_one(PreviewPane)
        if pane.has_class("visible"):
            assert pane.has_class("image") and first.title in str(pane.query_one("#preview-text").render())
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert isinstance(image_app.screen, imageview.ImageScreen)
        assert image_app.screen.result == images.result_of(grid.books[0])
        licence = str(image_app.screen.query_one("#image-licence").render())
        assert images.mark(images.result_of(first))[1] in licence and f"“{first.title}”" in licence
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert image_app.screen is main
        await pilot.press("t")  # another tab: the list again
        await pilot.pause(0.8)
        assert not main.has_class("image-tab") and main.query_one(BookList).grid is None


async def test_the_grid_with_kitty_pictures(image_app, monkeypatch):
    from lectern.imagegrid import ImageGrid

    monkeypatch.setattr(graphics, "supported", lambda: True)
    monkeypatch.setattr(graphics, "cell_size", lambda columns, rows: (10, 20))
    written = []
    async with image_app.run_test(size=(120, 40)) as pilot:
        monkeypatch.setattr(image_app, "_write", written.append)
        grid = image_app.screen.query_one(ImageGrid)
        await _settle(pilot, grid, 6)
        await pilot.pause(0.2)
        thumb = grid.thumbs[grid.books[0].id]
        assert thumb.picture is not None and thumb.rows is None
        row = grid.render_line(0)
        assert any(graphics.PLACEHOLDER in segment.text for segment in row)
        shown = set(grid._shown)
        assert shown and all(image_app._sent.get(grid._shown[i].id) for i in shown)
        first = grid._shown[grid.books[0].id]
        await pilot.press("G")  # to the end: the first row leaves the screen and is forgotten
        await pilot.pause(0.5)
        assert grid.books[0].id not in grid._shown and first.id not in image_app._sent
        assert any("a=d" in sequence for sequence in written)


async def test_saving_and_inserting_into_a_temp_vault(image_app, tmp_path, monkeypatch):
    from lectern.imagegrid import ImageGrid

    monkeypatch.setattr(graphics, "supported", lambda: False)
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "app.json").write_text(json.dumps({"attachmentFolderPath": "assets"}))
    picture = png(tmp_path / "full.png", (40, 30))
    monkeypatch.setattr(imageview, "fetch", lambda url, tick=None: picture)
    async with image_app.run_test(size=(120, 40)) as pilot:
        image_app.notes.configure(vault, "Reading")
        note = notebook.directory(image_app.notes) / "Lighthouses.md"
        note.write_text("# Lighthouses\n", encoding="utf-8")
        image_app.notebook_path = note
        grid = image_app.screen.query_one(ImageGrid)
        await _settle(pilot, grid)
        await pilot.press("w")
        for _ in range(40):
            await pilot.pause(0.05)
            if list((vault / "assets").glob("*.png")):
                break
        saved = list((vault / "assets").glob("*.png"))
        first, second = images.result_of(grid.books[0]), images.result_of(grid.books[1])
        assert len(saved) == 1 and saved[0].name.startswith(f"{first.title} ({first.source} ")
        await pilot.press("l", "n")
        for _ in range(40):
            await pilot.pause(0.05)
            if "![[" in note.read_text():
                break
        content = note.read_text()
        assert f"![[{second.title} ({second.source} " in content and f"*{images.attribution(second)}*" in content
        await pilot.press("c")
        await pilot.pause(0.1)
        bib = (notebook.directory(image_app.notes) / "references.bib").read_text()
        assert "@misc{" in bib and second.title in bib
        await pilot.press("Y")
        assert image_app.clipboard == images.attribution(second)


async def test_images_in_the_shelf_or_elsewhere_open_in_the_viewer(image_app, monkeypatch):
    monkeypatch.setattr(graphics, "supported", lambda: False)
    async with image_app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        book = results(1)[0]
        image_app.open_book(book)
        await pilot.pause(0.1)
        assert isinstance(image_app.screen, imageview.ImageScreen) and image_app.screen.result.title == "Picture 0"
