"""The image sources of the 🖼 Images tab, one function each, all read-only.

Without a key:

- Wikimedia Commons — the MediaWiki API (generator=search in the File
  namespace, imageinfo with extmetadata); its start page is the Picture of the
  Day (Wikipedia's featured feed) and the newest Featured pictures.
- Openverse — api.openverse.org/v1/images (anonymous: 100 requests a minute,
  1000 a day, thumbnails included).
- NASA Image and Video Library — images-api.nasa.gov/search; recent.json.
- The Met — collectionapi.metmuseum.org v1.1 search, then each object;
  only public-domain objects' images are kept.
- Cleveland Museum of Art — openaccess-api.clevelandart.org, CC0 only.
- Smithsonian Open Access — api.si.edu (api.data.gov's DEMO_KEY, or a key).
- Europeana — api.europeana.eu (the public demo key, or a key), reusability=open.
- Internet Archive — advancedsearch, mediatype:image, downloadable items.
- 4chan — the read-only JSON API (a.4cdn.org), worksafe boards only, one
  request a second, If-Modified-Since.
- DeviantArt — its RSS (non-adult only); with app keys its API, mature_content=false.
- Danbooru and Safebooru — rating:general in the query, and the rating checked
  again on every post.

With a key of the reader's: Unsplash, Pexels, Brave image search, Flickr Commons.

Left out: the Art Institute of Chicago (its IIIF image server refuses
programs: 403) and the Library of Congress (loc.gov refuses programs: 403).
"""

from __future__ import annotations

import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import formatdate
from typing import Callable
from urllib.parse import quote

import httpx
from lxml import etree

from lectern import images, net, remote, social
from lectern.images import (
    FREE, RESERVED, RESTRICTED, UNKNOWN, ImageResult, clean_url, licence_from_url, licence_status, number, plain,
)
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, no_tick

Warn = Callable[[str], None]
PER_SOURCE = 24  # results asked of each source
THUMB_WIDTH = 320


def _quiet(message: str) -> None:
    pass


def _get(http: httpx.Client, url: str, params=None, tick: Tick = no_tick, gap: float = 1.0, headers: dict | None = None) -> httpx.Response:
    """A polite GET: paced per host; 429 and Retry-After honoured."""
    social.pace(httpx.URL(url).host, tick, gap)
    if not headers:
        return remote.get(http, url, params, tick, MAX_SEARCH_WAIT)
    tick()
    response = http.get(url, params=params, headers=headers)
    response.raise_for_status()
    return response


def _json(http: httpx.Client, url: str, params=None, tick: Tick = no_tick, gap: float = 1.0, headers: dict | None = None):
    return _get(http, url, params, tick, gap, headers).json()


def _first(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "").strip()


# -- dispatch --------------------------------------------------------------------------


def search(http: httpx.Client, source: str, words: str, tick: Tick = no_tick, warn: Warn = _quiet) -> list[ImageResult]:
    functions = {
        "commons": commons_search, "openverse": openverse_search, "nasa": nasa_search, "met": met_search,
        "cleveland": cleveland_search, "smithsonian": smithsonian_search, "europeana": europeana_search,
        "iaimages": archive_search, "chan": chan_search, "deviantart": deviantart_search, "danbooru": danbooru_search,
        "safebooru": safebooru_search, "unsplash": unsplash_search, "pexels": pexels_search,
        "braveimages": brave_search, "flickr": flickr_search,
    }
    if source not in functions:
        raise ValueError(f"unknown image source {source!r}")
    return functions[source](http, words, tick)


def featured(http: httpx.Client, source: str, tick: Tick = no_tick, warn: Warn = _quiet) -> list[ImageResult]:
    """What a source shows before a search: something pleasant, cheaply. [] for those that would spend a quota."""
    if source == "commons":
        return commons_featured(http, tick, warn)
    if source == "nasa":
        return nasa_recent(http, tick)
    if source == "met":
        return met_highlights(http, tick)
    if source == "cleveland":
        return cleveland_highlights(http, tick)
    if source == "chan":
        return chan_search(http, "", tick)
    if source == "deviantart":
        return deviantart_search(http, "", tick)
    if source in ("danbooru", "safebooru"):
        return search(http, source, "", tick, warn)
    return []  # Openverse, the Smithsonian, Europeana and keyed sources: on a search only


def random_pick(http: httpx.Client, source: str, count: int, tick: Tick = no_tick, warn: Warn = _quiet) -> list[ImageResult] | None:
    """The source's own random images, or None to search a random word instead."""
    if source == "commons":
        return commons_random(http, count, tick)
    if source == "met":
        return met_highlights(http, tick, count)
    if source == "cleveland":
        return cleveland_highlights(http, tick, count, everything=True)
    if source in ("chan", "nasa"):
        found = featured(http, source, tick, warn)
        return random.sample(found, min(count, len(found)))
    return None


def resolve(http: httpx.Client, result: ImageResult, tick: Tick = no_tick) -> ImageResult:
    if result.source == "iaimages":
        return archive_resolve(http, result, tick)
    return result


# -- Wikimedia Commons ---------------------------------------------------------------------

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
FEATURED_FEED = "https://en.wikipedia.org/api/rest_v1/feed/featured/{day:%Y/%m/%d}"
FEATURED_CATEGORY = "Category:Featured pictures on Wikimedia Commons"
_EXTMETADATA = "ImageDescription|Artist|LicenseShortName|LicenseUrl|UsageTerms|Credit|DateTimeOriginal|ObjectName"
WIKI_GAP = 1.0


def _commons_params(**extra: str) -> dict:
    return {
        "action": "query", "format": "json", "formatversion": "2", "prop": "imageinfo",
        "iiprop": "url|extmetadata|size|mime", "iiurlwidth": str(THUMB_WIDTH), "iiextmetadatafilter": _EXTMETADATA, **extra,
    }


def _sized(thumb: str, width: int) -> str:
    """A Commons thumbnail's address in another standard width."""
    return re.sub(r"/\d+px-", f"/{width}px-", thumb, count=1)


def commons_page(page: dict) -> ImageResult | None:
    """A result of a File page with its imageinfo."""
    info = (page.get("imageinfo") or [{}])[0]
    if not str(info.get("mime", "image/")).startswith("image/") or not info.get("url"):
        return None
    meta = info.get("extmetadata") or {}

    def value(name: str, limit: int = 0) -> str:
        return plain(str((meta.get(name) or {}).get("value", "")), limit)

    name = page.get("title", "").removeprefix("File:")
    title = value("ObjectName") or re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name)
    licence = value("LicenseShortName") or value("UsageTerms")
    licence_url = value("LicenseUrl")
    thumb = clean_url(info.get("thumburl", ""))
    width, height = number(info.get("width")), number(info.get("height"))
    view = clean_url(_sized(thumb, 1280)) if thumb and width > 1600 else ""
    status = licence_status(licence, licence_url)
    return ImageResult(
        "commons", name, title, creator=value("Artist", 120), page_url=clean_url(info.get("descriptionurl", "")),
        image_url=clean_url(info["url"]), thumb_url=thumb, view_url=view, width=width, height=height,
        licence=licence, licence_url=licence_url, status=status if status != RESERVED else UNKNOWN,
        date=value("DateTimeOriginal")[:10], description=value("ImageDescription", 1200), credit=value("Credit", 200),
    )


def _commons_pages(data: dict) -> list[ImageResult]:
    if "error" in data:
        raise RuntimeError(data["error"].get("info", "Commons refused the search"))
    pages = sorted(data.get("query", {}).get("pages", []), key=lambda page: page.get("index", 0))
    return [found for page in pages if (found := commons_page(page))]


def commons_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, COMMONS_API, _commons_params(
        generator="search", gsrsearch=words, gsrnamespace="6", gsrlimit=str(PER_SOURCE),
    ), tick, WIKI_GAP)
    return _commons_pages(data)


def commons_random(http: httpx.Client, count: int, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, COMMONS_API, _commons_params(generator="random", grnnamespace="6", grnlimit=str(min(50, count * 2))), tick, WIKI_GAP)
    return _commons_pages(data)[:count]


def potd(feed: dict) -> ImageResult | None:
    """The Picture of the Day of Wikipedia's featured feed."""
    image = feed.get("image") or {}
    full = (image.get("image") or {}).get("source", "")
    if not full:
        return None
    name = image.get("title", "").removeprefix("File:")
    licence = image.get("license") or {}
    thumb = (image.get("thumbnail") or {}).get("source", "")
    return ImageResult(
        "commons", name, re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name), creator=plain((image.get("artist") or {}).get("text", ""), 120),
        page_url=clean_url(image.get("file_page", "")), image_url=clean_url(full),
        thumb_url=clean_url(_sized(thumb, 330)) if thumb else "", view_url=clean_url(thumb),
        width=number((image.get("image") or {}).get("width")), height=number((image.get("image") or {}).get("height")),
        licence=licence.get("type", ""), licence_url=licence.get("url", ""),
        status=licence_status(licence.get("type", ""), licence.get("url", "")),
        description=plain((image.get("description") or {}).get("text", ""), 1200),
        credit="Picture of the Day",
    )


def commons_featured(http: httpx.Client, tick: Tick = no_tick, warn: Warn = _quiet, today: datetime | None = None) -> list[ImageResult]:
    out: list[ImageResult] = []
    day = today or datetime.now(UTC)
    for when in (day, day - timedelta(1)):
        try:
            found = potd(_json(http, FEATURED_FEED.format(day=when), None, tick, WIKI_GAP))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (400, 404, 501):
                raise
            continue
        if found:
            out.append(found)
            break
    data = _json(http, COMMONS_API, _commons_params(
        generator="categorymembers", gcmtitle=FEATURED_CATEGORY, gcmtype="file", gcmsort="timestamp", gcmdir="desc",
        gcmlimit=str(PER_SOURCE),
    ), tick, WIKI_GAP)
    seen = {result.key for result in out}
    return out + [result for result in _commons_pages(data) if result.key not in seen]


# -- Openverse ----------------------------------------------------------------------------------

OPENVERSE = "https://api.openverse.org/v1/images/"


def openverse_licence(item: dict) -> tuple[str, str]:
    code, version = str(item.get("license", "")).lower(), str(item.get("license_version", "") or "")
    if code == "cc0":
        name = "CC0 1.0"
    elif code == "pdm":
        name = "Public Domain Mark"
    elif code:
        name = f"CC {code.upper()} {version}".strip()
    else:
        name = ""
    return name, str(item.get("license_url", "") or "")


def openverse_item(item: dict) -> ImageResult | None:
    if item.get("mature") or not item.get("url"):
        return None
    name, url = openverse_licence(item)
    provider = item.get("source") or item.get("provider") or ""
    return ImageResult(
        "openverse", str(item.get("id", "")), plain(item.get("title") or "untitled", 200), creator=plain(item.get("creator") or "", 120),
        page_url=clean_url(item.get("foreign_landing_url", "")), image_url=clean_url(item["url"]),
        thumb_url=clean_url(item.get("thumbnail", "")), width=number(item.get("width")), height=number(item.get("height")),
        licence=name, licence_url=url, status=licence_status(name, url), credit=f"via {provider}" if provider else "",
        creator_url=clean_url(item.get("creator_url") or ""),
    )


def openverse_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, OPENVERSE, {"q": words, "page_size": "20", "mature": "false"}, tick)
    return [found for item in data.get("results", []) if (found := openverse_item(item))]


# -- NASA --------------------------------------------------------------------------------------

NASA_SEARCH = "https://images-api.nasa.gov/search"
NASA_RECENT = "https://images-assets.nasa.gov/recent.json"
NASA_LICENCE = ("NASA media: no known copyright (U.S. Government)", "https://www.nasa.gov/nasa-brand-center/images-and-media/")


def nasa_item(item: dict) -> ImageResult | None:
    data = (item.get("data") or [{}])[0]
    if data.get("media_type") != "image" or not data.get("nasa_id"):
        return None
    links = item.get("links") or []

    def link(*wanted: str) -> dict:
        for want in wanted:
            for found in links:
                if found.get("rel") == want or want in str(found.get("href", "")):
                    return found
        return {}

    thumb = link("preview", "~thumb")
    canonical = link("canonical", "~orig")
    large = link("~large", "~medium")
    identifier = data["nasa_id"]
    full = canonical.get("href") or str(thumb.get("href", "")).replace("~thumb", "~orig")
    who = data.get("photographer") or data.get("secondary_creator") or (f"NASA {data['center']}" if data.get("center") else "NASA")
    return ImageResult(
        "nasa", identifier, plain(data.get("title") or identifier, 200), creator=plain(who, 120),
        page_url=f"https://images.nasa.gov/details/{quote(identifier)}", image_url=clean_url(full),
        thumb_url=clean_url(thumb.get("href", "")), view_url=clean_url(large.get("href", "")),
        width=number(canonical.get("width")), height=number(canonical.get("height")),
        licence=NASA_LICENCE[0], licence_url=NASA_LICENCE[1], status=FREE, date=str(data.get("date_created", ""))[:10],
        description=plain(data.get("description") or "", 1200),
        credit="NASA (third-party material may be copyrighted)",
    )


def _nasa_items(data: dict) -> list[ImageResult]:
    return [found for item in (data.get("collection") or {}).get("items", []) if (found := nasa_item(item))]


def nasa_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    return _nasa_items(_json(http, NASA_SEARCH, {"q": words, "media_type": "image", "page_size": str(PER_SOURCE)}, tick))


def nasa_recent(http: httpx.Client, tick: Tick = no_tick) -> list[ImageResult]:
    return _nasa_items(_json(http, NASA_RECENT, None, tick))[:PER_SOURCE]


# -- The Met -------------------------------------------------------------------------------------

MET = "https://collectionapi.metmuseum.org/public/collection/v1.1"
MET_OBJECT = "https://collectionapi.metmuseum.org/public/collection/v1/objects/{id}"
MET_MAX = 12  # objects asked for, one request each
MET_WORKERS = 4  # The Met allows 80 requests a second; four at once is plenty
CC0 = ("Public domain (CC0)", "https://creativecommons.org/publicdomain/zero/1.0/")


def met_object(data: dict) -> ImageResult | None:
    """A public-domain object with an image; None for anything else."""
    if not data.get("isPublicDomain") or not data.get("primaryImage"):
        return None
    facts = [data.get("medium") or "", data.get("department") or "", data.get("culture") or ""]
    return ImageResult(
        "met", str(data.get("objectID", "")), plain(data.get("title") or "Untitled", 200),
        creator=plain(data.get("artistDisplayName") or "", 120), page_url=clean_url(data.get("objectURL", "")),
        image_url=clean_url(data["primaryImage"]), thumb_url=clean_url(data.get("primaryImageSmall") or data["primaryImage"]),
        view_url=clean_url(data.get("primaryImageSmall") or ""), licence=CC0[0], licence_url=CC0[1], status=FREE,
        date=plain(str(data.get("objectDate") or "")), description=" · ".join(fact for fact in facts if fact),
        credit=plain(data.get("creditLine") or ""), creator_url=clean_url(data.get("artistWikidata_URL") or ""),
    )


def _met_objects(http: httpx.Client, ids: list[int], tick: Tick) -> list[ImageResult]:
    def one(identifier: int) -> ImageResult | None:
        try:
            return met_object(_json(http, MET_OBJECT.format(id=identifier), None, tick, 0.05))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise

    with ThreadPoolExecutor(MET_WORKERS) as pool:
        return [found for found in pool.map(one, ids[:MET_MAX]) if found]


def met_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, f"{MET}/search", {
        "q": words, "hasImages": "true", "isPublicDomain": "true", "limit": str(MET_MAX),
    }, tick, 0.1)
    return _met_objects(http, list(data.get("objectIDs") or []), tick)


def met_highlights(http: httpx.Client, tick: Tick = no_tick, count: int = 8) -> list[ImageResult]:
    params = {"q": "*", "isHighlight": "true", "hasImages": "true", "isPublicDomain": "true", "limit": "1"}
    total = number(_json(http, f"{MET}/search", params, tick, 0.1).get("total"))
    offset = random.randrange(max(1, total - count)) if total > count else 0
    data = _json(http, f"{MET}/search", {**params, "limit": str(count), "offset": str(offset)}, tick, 0.1)
    return _met_objects(http, list(data.get("objectIDs") or []), tick)


# -- Cleveland Museum of Art ---------------------------------------------------------------------------

CLEVELAND = "https://openaccess-api.clevelandart.org/api/artworks/"


def cleveland_item(item: dict) -> ImageResult | None:
    pictures = item.get("images") or {}
    web, best = pictures.get("web") or {}, pictures.get("print") or pictures.get("web") or {}
    if not web.get("url") or str(item.get("share_license_status", "")).upper() != "CC0":
        return None
    creators = item.get("creators") or []
    return ImageResult(
        "cleveland", str(item.get("id", "")), plain(item.get("title") or "Untitled", 200),
        creator=plain(creators[0].get("description", "") if creators else "", 120), page_url=clean_url(item.get("url", "")),
        image_url=clean_url(best.get("url", "")), thumb_url=clean_url(web["url"]), view_url=clean_url(web["url"]),
        width=number(best.get("width")), height=number(best.get("height")), licence=CC0[0], licence_url=CC0[1], status=FREE,
        date=plain(str(item.get("creation_date") or "")), description=plain(item.get("tombstone") or "", 1200),
        credit=plain(item.get("credit_line") or ""),
    )


def cleveland_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, CLEVELAND, {"q": words, "cc0": "1", "has_image": "1", "limit": str(PER_SOURCE)}, tick)
    return [found for item in data.get("data", []) if (found := cleveland_item(item))]


def cleveland_highlights(http: httpx.Client, tick: Tick = no_tick, count: int = 12, everything: bool = False) -> list[ImageResult]:
    params = {"cc0": "1", "has_image": "1", "limit": "1", **({} if everything else {"highlight": "1"})}
    total = number((_json(http, CLEVELAND, params, tick).get("info") or {}).get("total"))
    skip = random.randrange(max(1, total - count)) if total > count else 0
    data = _json(http, CLEVELAND, {**params, "limit": str(count), "skip": str(skip)}, tick)
    return [found for item in data.get("data", []) if (found := cleveland_item(item))]


# -- Smithsonian Open Access ------------------------------------------------------------------------------

SMITHSONIAN = "https://api.si.edu/openaccess/api/v1.0/category/art_design/search"


def smithsonian_row(row: dict) -> ImageResult | None:
    content = row.get("content") or {}
    plainer = content.get("descriptiveNonRepeating") or {}
    media = [m for m in ((plainer.get("online_media") or {}).get("media") or []) if m.get("type") == "Images"]
    media = [m for m in media if str((m.get("usage") or {}).get("access", "")).upper() == "CC0"]
    if not media:
        return None
    first = media[0]
    resources = {r.get("label", ""): r.get("url", "") for r in first.get("resources") or []}
    names = (content.get("freetext") or {}).get("name") or []
    dates = (content.get("freetext") or {}).get("date") or []
    base = first.get("content", "")
    return ImageResult(
        "smithsonian", str(row.get("id", "")), plain(row.get("title") or "Untitled", 200),
        creator=plain(names[0].get("content", "") if names else "", 120),
        page_url=clean_url(plainer.get("record_link") or plainer.get("guid") or ""),
        image_url=clean_url(resources.get("High-resolution JPEG") or base),
        thumb_url=clean_url(f"{base}&max=300" if "deliveryService" in base else resources.get("Thumbnail Image", base)),
        view_url=clean_url(resources.get("Screen Image") or base), width=number(first.get("width")), height=number(first.get("height")),
        licence=CC0[0], licence_url=CC0[1], status=FREE, date=plain(dates[0].get("content", "") if dates else ""),
        credit=plain(plainer.get("data_source") or ""),
    )


def smithsonian_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    key = images.get_key("smithsonian") or "DEMO_KEY"
    data = _json(http, SMITHSONIAN, {"q": words, "rows": str(PER_SOURCE), "api_key": key}, tick)
    return [found for row in (data.get("response") or {}).get("rows", []) if (found := smithsonian_row(row))]


# -- Europeana -----------------------------------------------------------------------------------------------

EUROPEANA = "https://api.europeana.eu/record/v2/search.json"
EUROPEANA_DEMO = "api2demo"


def europeana_item(item: dict) -> ImageResult | None:
    full, preview = _first(item.get("edmIsShownBy")), _first(item.get("edmPreview"))
    if not (full or preview):
        return None
    rights = _first(item.get("rights"))
    name = licence_from_url(rights)
    status = licence_status(name, rights) if name else UNKNOWN
    return ImageResult(
        "europeana", str(item.get("id", "")), plain(_first(item.get("title")) or "Untitled", 200),
        creator=plain(_first(item.get("dcCreator")), 120),
        page_url=clean_url(item.get("guid") or _first(item.get("edmIsShownAt"))), image_url=clean_url(full),
        thumb_url=clean_url(preview), licence=name or "rights statement", licence_url=rights, status=status,
        date=_first(item.get("year")), description=plain(_first(item.get("dcDescription")), 1200),
        credit=plain(_first(item.get("dataProvider"))),
    )


def europeana_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, EUROPEANA, {
        "wskey": images.get_key("europeana") or EUROPEANA_DEMO, "query": words, "reusability": "open", "media": "true",
        "qf": "TYPE:IMAGE", "rows": str(PER_SOURCE), "profile": "standard",
    }, tick)
    if data.get("success") is False:
        raise RuntimeError(str(data.get("error") or "Europeana refused the search"))
    return [found for item in data.get("items", []) if (found := europeana_item(item))]


# -- Internet Archive images ---------------------------------------------------------------------------------

ARCHIVE_SEARCH = "https://archive.org/advancedsearch.php"
_IMAGE_FORMATS = ("JPEG", "PNG", "GIF", "JPEG 2000")


def archive_doc(doc: dict) -> ImageResult | None:
    identifier = doc.get("identifier")
    if not identifier:
        return None
    url = _first(doc.get("licenseurl"))
    rights = plain(_first(doc.get("rights")), 200)
    creator = plain(_first(doc.get("creator")), 120)
    name = licence_from_url(url) or rights
    status = licence_status(name, url) if (name or url) else (RESERVED if re.search(r"©|all rights reserved", creator, re.I) else UNKNOWN)
    return ImageResult(
        "iaimages", identifier, plain(_first(doc.get("title")) or identifier, 200), creator=creator,
        page_url=f"https://archive.org/details/{quote(identifier)}", thumb_url=f"https://archive.org/services/img/{quote(identifier)}",
        licence=name, licence_url=url, status=status, date=_first(doc.get("date"))[:10],
        description=plain(_first(doc.get("description")), 1200),
    )


def archive_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    query = f"({words}) AND mediatype:image AND NOT access-restricted-item:true"
    data = _json(http, ARCHIVE_SEARCH, [
        ("q", query), *(("fl[]", f) for f in ("identifier", "title", "creator", "date", "licenseurl", "rights", "description")),
        ("rows", str(PER_SOURCE)), ("output", "json"),
    ], tick)
    return [found for doc in (data.get("response") or {}).get("docs", []) if (found := archive_doc(doc))]


def archive_resolve(http: httpx.Client, result: ImageResult, tick: Tick = no_tick) -> ImageResult:
    """The largest picture of an item, from its file list."""
    from dataclasses import replace

    data = _json(http, f"https://archive.org/metadata/{quote(result.key, safe='')}/files", None, tick)
    files = [f for f in data.get("result") or [] if f.get("format") in _IMAGE_FORMATS and f.get("private") != "true" and "name" in f]
    if not files:
        raise ValueError("the item has no downloadable picture")
    best = max(files, key=lambda f: number(f.get("size")))
    url = f"https://archive.org/download/{quote(result.key, safe='')}/{quote(best['name'])}"
    return replace(result, image_url=url, width=number(best.get("width")), height=number(best.get("height")))


# -- 4chan (worksafe boards only) -------------------------------------------------------------------------------

CHAN_API = "https://a.4cdn.org"
CHAN_IMAGES = "https://i.4cdn.org"
CHAN_GAP = 1.0  # the API's rule: at most one request a second
_SHOWN = (".jpg", ".jpeg", ".png", ".gif", ".webp")
_modified: dict[str, tuple[str, object]] = {}  # url -> (Last-Modified, data)
_modified_lock = threading.Lock()


def chan_get(http: httpx.Client, url: str, tick: Tick = no_tick):
    """JSON of the 4chan API with If-Modified-Since; None for a thread or board that is gone (404)."""
    with _modified_lock:
        known = _modified.get(url)
    headers = {"If-Modified-Since": known[0]} if known else {}
    social.pace(httpx.URL(url).host, tick, CHAN_GAP)
    tick()
    response = http.get(url, headers=headers)
    if response.status_code == 304 and known:
        return known[1]
    if response.status_code == 404:
        return None
    response.raise_for_status()
    data = response.json()
    stamp = response.headers.get("Last-Modified") or formatdate(usegmt=True)
    with _modified_lock:
        _modified[url] = (stamp, data)
        while len(_modified) > 64:
            del _modified[next(iter(_modified))]
    return data


def worksafe_boards(http: httpx.Client, tick: Tick = no_tick) -> dict[str, str]:
    """The worksafe boards (ws_board 1) by name, with their titles; asked for once a day."""

    def load() -> dict[str, str]:
        data = chan_get(http, f"{CHAN_API}/boards.json", tick) or {}
        return {b["board"]: b.get("title", b["board"]) for b in data.get("boards", []) if b.get("ws_board") == 1 and "board" in b}

    return social.cached(("chan-boards",), load, 86400.0)


def chan_post(board: str, post: dict, thread: int) -> ImageResult | None:
    ext = str(post.get("ext", "")).lower()
    if "tim" not in post or ext not in _SHOWN or post.get("filedeleted") or post.get("spoiler") or post.get("sticky"):
        return None
    comment = plain(post.get("com") or "", 600)
    title = plain(post.get("sub") or "", 120) or (comment[:80] + ("…" if len(comment) > 80 else "")) or f"{post.get('filename', 'image')}{ext}"
    when = datetime.fromtimestamp(number(post.get("time")), UTC).date().isoformat() if post.get("time") else ""
    number_ = post.get("no")
    return ImageResult(
        "chan", f"{board}/{number_}", title, creator=plain(post.get("name") or "Anonymous", 60),
        page_url=f"https://boards.4chan.org/{board}/thread/{thread}#p{number_}",
        image_url=f"{CHAN_IMAGES}/{board}/{post['tim']}{ext}", thumb_url=f"{CHAN_IMAGES}/{board}/{post['tim']}s.jpg",
        width=number(post.get("w")), height=number(post.get("h")),
        licence="unknown: assume © the artist, all rights reserved", status=RESERVED, date=when, description=comment,
        credit=f"/{board}/ (threads are short-lived; the image may be gone)",
    )


def chan_catalog(board: str, data: list, threads_only: bool = False) -> list[ImageResult]:
    """The posts with pictures of a board's catalogue: each thread's first post, and its last replies unless ``threads_only``."""
    out = []
    for page in data or []:
        for thread in page.get("threads", []):
            for post in [thread, *([] if threads_only else thread.get("last_replies") or [])]:
                found = chan_post(board, post, thread.get("no", 0))
                if found:
                    out.append(found)
    return out


def chan_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    """Posts with images in the catalogues of the chosen worksafe boards whose words match; without words, the threads."""
    safe = worksafe_boards(http, tick)
    boards = [board for board in images.settings.boards if board in safe]
    wanted = [word.lower() for word in words.split()]
    found: list[list[ImageResult]] = []
    for board in boards:
        posts = chan_catalog(board, chan_get(http, f"{CHAN_API}/{board}/catalog.json", tick) or [], threads_only=not wanted)
        if wanted:
            posts = [p for p in posts if all(w in f"{p.title} {p.description}".lower() for w in wanted)]
        found.append(posts)
    out = []
    for row in range(max((len(posts) for posts in found), default=0)):
        out += [posts[row] for posts in found if row < len(posts)]
    return out[:SEARCH_LIMIT]


# -- DeviantArt ----------------------------------------------------------------------------------------------------

DEVIANTART_RSS = "https://backend.deviantart.com/rss.xml"
DEVIANTART_TOKEN = "https://www.deviantart.com/oauth2/token"
DEVIANTART_API = "https://www.deviantart.com/api/v1/oauth2"
_MEDIA = "{http://search.yahoo.com/mrss/}"
_token: dict[str, tuple[float, str]] = {}


def deviantart_rss(data: bytes) -> list[ImageResult]:
    """The non-adult deviations of DeviantArt's RSS."""
    root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True, recover=True))
    out = []
    for item in root.iter("item"):
        if (item.findtext(f"{_MEDIA}rating") or "").strip().lower() != "nonadult":
            continue  # adult, or not said: left out
        content = item.find(f"{_MEDIA}content")
        if content is None or content.get("medium", "image") != "image" or not content.get("url"):
            continue
        thumbs = item.findall(f"{_MEDIA}thumbnail")
        thumb = max(thumbs, key=lambda t: number(t.get("width")), default=None)
        credits = [c.text or "" for c in item.findall(f"{_MEDIA}credit") if not (c.text or "").startswith("http")]
        link = (item.findtext("link") or "").strip()
        out.append(ImageResult(
            "deviantart", link.rsplit("-", 1)[-1] or link, plain(item.findtext("title") or "Untitled", 200),
            creator=plain(credits[0] if credits else "", 80), page_url=clean_url(link),
            image_url=content.get("url", ""), thumb_url=thumb.get("url", "") if thumb is not None else content.get("url", ""),
            width=number(content.get("width")), height=number(content.get("height")),
            licence=plain(item.findtext(f"{_MEDIA}copyright") or "") or "© the artist", status=RESERVED,
            description=plain(item.findtext(f"{_MEDIA}description") or "", 600),
        ))
    return out


def deviantart_api_item(item: dict) -> ImageResult | None:
    content = item.get("content") or {}
    if item.get("is_mature") or not content.get("src"):
        return None
    thumbs = item.get("thumbs") or []
    author = (item.get("author") or {}).get("username", "")
    return ImageResult(
        "deviantart", str(item.get("deviationid", "")), plain(item.get("title") or "Untitled", 200), creator=author,
        page_url=clean_url(item.get("url", "")), image_url=content["src"], thumb_url=(thumbs[-1] if thumbs else content).get("src", ""),
        width=number(content.get("width")), height=number(content.get("height")),
        licence=f"© {author or 'the artist'}", status=RESERVED,
    )


def _deviantart_token(http: httpx.Client, keys: str, tick: Tick) -> str:
    import time

    known = _token.get(keys)
    if known and known[0] > time.monotonic():
        return known[1]
    client_id, _, secret = keys.partition(":")
    social.pace(httpx.URL(DEVIANTART_TOKEN).host, tick)
    response = http.post(DEVIANTART_TOKEN, data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret})
    response.raise_for_status()
    data = response.json()
    _token[keys] = (time.monotonic() + number(data.get("expires_in")) - 60, data["access_token"])
    return data["access_token"]


def deviantart_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    keys = images.get_key("deviantart")
    if keys:
        token = _deviantart_token(http, keys, tick)
        path = "browse/newest" if words else "browse/popular"
        data = _json(http, f"{DEVIANTART_API}/{path}", {"q": words, "limit": "24", "mature_content": "false"}, tick,
                     headers={"Authorization": f"Bearer {token}"})
        return [found for item in data.get("results", []) if (found := deviantart_api_item(item))]
    response = _get(http, DEVIANTART_RSS, {"type": "deviation", "q": words or "boost:popular"}, tick)
    return deviantart_rss(response.content)[:PER_SOURCE]


# -- Danbooru and Safebooru: general ratings only -----------------------------------------------------------------------

DANBOORU = "https://danbooru.donmai.us/posts.json"
SAFEBOORU = "https://safebooru.org/index.php"
# Never shown, whatever their rating says.
_BLOCKED_TAGS = frozenset({
    "loli", "shota", "nude", "nipples", "underwear", "panties", "lingerie", "cleavage", "swimsuit", "bikini", "ass",
    "breasts", "large_breasts", "pantyshot", "sexually_suggestive", "suggestive", "blood", "gore", "guro", "nsfw",
})


def booru_tags(words: str) -> str:
    """Words as a booru's tags: one tag of all the words ("red hair" → red_hair), or words already tagged."""
    words = re.sub(r"\b(rating|order|status):\S+", "", words).strip()
    if not words:
        return ""
    return words if "_" in words else "_".join(words.lower().split())


def _blocked(tags: str) -> bool:
    return bool(_BLOCKED_TAGS & set(tags.lower().split()))


def danbooru_post(post: dict) -> ImageResult | None:
    if post.get("rating") != "g" or not post.get("file_url") or post.get("is_banned") or post.get("is_deleted"):
        return None
    if str(post.get("file_ext", "")).lower() not in ("jpg", "jpeg", "png", "gif", "webp") or _blocked(post.get("tag_string", "")):
        return None
    characters = [tag.replace("_", " ") for tag in post.get("tag_string_character", "").split()[:2]]
    work = [tag.replace("_", " ") for tag in post.get("tag_string_copyright", "").split()[:1]]
    title = ", ".join(characters)
    if work and work[0] not in title:
        title += f" ({work[0]})" if title else work[0]
    title = title or f"Danbooru #{post.get('id')}"
    artist = post.get("tag_string_artist", "").replace("_", " ")
    return ImageResult(
        "danbooru", str(post.get("id", "")), title.strip(), creator=artist,
        page_url=f"https://danbooru.donmai.us/posts/{post.get('id')}", image_url=post["file_url"],
        view_url=post.get("large_file_url", ""), thumb_url=post.get("preview_file_url") or post.get("large_file_url", ""),
        width=number(post.get("image_width")), height=number(post.get("image_height")),
        licence=f"© {artist or 'the artist'}", status=RESERVED, date=str(post.get("created_at", ""))[:10],
        credit=f"original: {post['source']}" if str(post.get("source", "")).startswith("http") else "",
    )


def danbooru_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    tags = booru_tags(words)
    query = f"{tags} rating:general" if tags else "rating:general order:rank"
    data = _json(http, DANBOORU, {"tags": query, "limit": str(PER_SOURCE)}, tick)
    return [found for post in data if isinstance(post, dict) and (found := danbooru_post(post))] if isinstance(data, list) else []


def safebooru_post(post: dict) -> ImageResult | None:
    if str(post.get("rating", "")).lower() not in ("general", "safe") or not post.get("file_url") or _blocked(post.get("tags", "")):
        return None
    identifier = post.get("id")
    tags = post.get("tags", "").split()
    return ImageResult(
        "safebooru", str(identifier), " ".join(tags[:4]).replace("_", " ") or f"Safebooru #{identifier}",
        page_url=f"https://safebooru.org/index.php?page=post&s=view&id={identifier}", image_url=post["file_url"],
        view_url=post.get("sample_url", ""), thumb_url=post.get("preview_url", ""),
        width=number(post.get("width")), height=number(post.get("height")), licence="© the artist (not named)", status=RESERVED,
        credit=f"original: {post['source']}" if str(post.get("source", "")).startswith("http") else "",
    )


def safebooru_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    tags = booru_tags(words)
    response = _get(http, SAFEBOORU, {
        "page": "dapi", "s": "post", "q": "index", "json": "1", "limit": str(PER_SOURCE),
        "tags": f"{tags} rating:general".strip(),
    }, tick)
    if not response.content.strip():
        return []  # nothing found: an empty answer
    data = response.json()
    return [found for post in data if isinstance(post, dict) and (found := safebooru_post(post))] if isinstance(data, list) else []


# -- with keys of the reader's ------------------------------------------------------------------------------------------

UNSPLASH = "https://api.unsplash.com"
PEXELS = "https://api.pexels.com/v1/search"
BRAVE_IMAGES = "https://api.search.brave.com/res/v1/images/search"
FLICKR = "https://api.flickr.com/services/rest/"


def _need(source: str) -> str:
    key = images.get_key(source)
    if not key:
        raise ValueError(f"{source} needs a key (the action image_key)")
    return key


def unsplash_item(item: dict) -> ImageResult | None:
    urls, user = item.get("urls") or {}, item.get("user") or {}
    if not urls:
        return None
    return ImageResult(
        "unsplash", str(item.get("id", "")), plain(item.get("description") or item.get("alt_description") or "Untitled", 200),
        creator=plain(user.get("name") or "", 120), page_url=clean_url((item.get("links") or {}).get("html", "")),
        image_url=urls.get("full") or urls.get("raw", ""), view_url=urls.get("regular", ""), thumb_url=urls.get("small") or urls.get("thumb", ""),
        width=number(item.get("width")), height=number(item.get("height")), licence="Unsplash License",
        licence_url="https://unsplash.com/license", status=RESTRICTED, date=str(item.get("created_at", ""))[:10],
        extra=(item.get("links") or {}).get("download_location", ""),
        creator_url=clean_url((user.get("links") or {}).get("html", "")),
    )


def unsplash_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, f"{UNSPLASH}/search/photos", {"query": words, "per_page": str(PER_SOURCE), "content_filter": "high"}, tick,
                 headers={"Authorization": f"Client-ID {_need('unsplash')}", "Accept-Version": "v1"})
    return [found for item in data.get("results", []) if (found := unsplash_item(item))]


def unsplash_downloaded(result: ImageResult) -> None:
    """Unsplash's guidelines: a download is reported to its download_location."""
    location = result.extra
    key = images.get_key("unsplash")
    if not location.startswith(UNSPLASH) or not key:
        return
    try:
        with net.client() as http:
            http.get(location, headers={"Authorization": f"Client-ID {key}"})
    except httpx.HTTPError:
        pass


def pexels_item(item: dict) -> ImageResult | None:
    src = item.get("src") or {}
    if not src:
        return None
    return ImageResult(
        "pexels", str(item.get("id", "")), plain(item.get("alt") or "Untitled", 200), creator=plain(item.get("photographer") or "", 120),
        page_url=clean_url(item.get("url", "")), image_url=src.get("original", ""), view_url=src.get("large2x") or src.get("large", ""),
        thumb_url=src.get("medium") or src.get("small", ""), width=number(item.get("width")), height=number(item.get("height")),
        licence="Pexels License", licence_url="https://www.pexels.com/license/", status=RESTRICTED,
        creator_url=clean_url(item.get("photographer_url", "")),
    )


def pexels_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, PEXELS, {"query": words, "per_page": str(PER_SOURCE)}, tick, headers={"Authorization": _need("pexels")})
    return [found for item in data.get("photos", []) if (found := pexels_item(item))]


def brave_item(item: dict) -> ImageResult | None:
    properties = item.get("properties") or {}
    full = properties.get("url", "")
    if not full:
        return None
    return ImageResult(
        "braveimages", full, plain(item.get("title") or "Untitled", 200), page_url=clean_url(item.get("url", "")),
        image_url=full, thumb_url=(item.get("thumbnail") or {}).get("src", ""),
        width=number(properties.get("width")), height=number(properties.get("height")),
        licence="unknown: assume all rights reserved", status=UNKNOWN, credit=plain(item.get("source") or ""),
    )


def brave_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, BRAVE_IMAGES, {"q": words, "count": str(PER_SOURCE), "safesearch": "strict"}, tick,
                 headers={"X-Subscription-Token": _need("braveimages"), "Accept": "application/json"})
    return [found for item in data.get("results", []) if (found := brave_item(item))]


def flickr_item(item: dict) -> ImageResult | None:
    thumb = item.get("url_q") or item.get("url_m") or ""
    if not thumb:
        return None
    owner, identifier = item.get("owner", ""), str(item.get("id", ""))
    return ImageResult(
        "flickr", identifier, plain(item.get("title") or "Untitled", 200), creator=plain(item.get("ownername") or "", 120),
        page_url=f"https://www.flickr.com/photos/{quote(owner)}/{quote(identifier)}", image_url=item.get("url_o") or item.get("url_l") or thumb,
        view_url=item.get("url_l", ""), thumb_url=thumb, width=number(item.get("width_o")), height=number(item.get("height_o")),
        licence="No known copyright restrictions (The Commons)", licence_url="https://www.flickr.com/commons/usage/", status=FREE,
        date=str(item.get("datetaken", ""))[:10],
    )


def flickr_search(http: httpx.Client, words: str, tick: Tick = no_tick) -> list[ImageResult]:
    data = _json(http, FLICKR, {
        "method": "flickr.photos.search", "api_key": _need("flickr"), "text": words, "is_commons": "true",
        "extras": "owner_name,url_q,url_m,url_l,url_o,date_taken", "per_page": str(PER_SOURCE), "format": "json",
        "nojsoncallback": "1", "safe_search": "1",
    }, tick)
    return [found for item in (data.get("photos") or {}).get("photo", []) if (found := flickr_item(item))]
