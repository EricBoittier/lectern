import pytest

from lectern.catalog import Catalog, connect

CSV = '''Text#,Type,Issued,Title,Language,Authors,Subjects,LoCC,Bookshelves
1342,Text,1998-06-01,Pride and Prejudice,en,"Austen, Jane, 1775-1817",Courtship -- Fiction; Sisters -- Fiction,PR,"Best Books Ever Listings; Category: Novels"
84,Text,1993-10-01,"Frankenstein; Or, The Modern Prometheus",en,"Shelley, Mary Wollstonecraft, 1797-1851",Horror tales; Science fiction,PR,"Category: Novels; Category: Science-Fiction & Fantasy"
2000,Text,2000-01-01,Don Quijote,es,"Cervantes Saavedra, Miguel de, 1547-1616",Knights and knighthood -- Fiction,PQ,Category: Novels
999,Sound,2005-01-01,Some audiobook,en,Nobody,,,
bad,Text,2005-01-01,Broken row,en,Nobody,,,
'''


@pytest.fixture
def csv_path(tmp_path):
    path = tmp_path / "pg_catalog.csv"
    path.write_text(CSV, encoding="utf-8")
    return path


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "catalog.db")


@pytest.fixture
def catalog(conn, csv_path):
    cat = Catalog(conn)
    cat.import_csv(csv_path)
    return cat


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Keep the developer's own terminal and editor settings out of the tests."""
    monkeypatch.setenv("KITTY_CONFIG_DIRECTORY", str(tmp_path / "no-kitty"))
    monkeypatch.delenv("NVIM", raising=False)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests that forget to fake a server must not reach a real one."""
    import httpx

    from lectern import net

    def refuse(request):
        raise httpx.ConnectError("no network in tests", request=request)

    monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(refuse)))


@pytest.fixture(autouse=True)
def no_welcome(monkeypatch):
    """The first-run welcome would stand in front of every test's screen."""
    from lectern.ui import welcome

    monkeypatch.setattr(welcome, "ENABLED", False)


@pytest.fixture(autouse=True)
def gutenberg_tab_first(monkeypatch):
    """Most tests search the small catalogue above as soon as the app starts.

    The real first tab is the Library (see test_ui's tests of the tab order),
    which would index the developer's own folders.
    """
    from lectern.ui import tabs

    monkeypatch.setattr(tabs, "DEFAULT_ORDER", ("gutenberg", *(s for s in tabs.DEFAULT_ORDER if s != "gutenberg")))
    monkeypatch.setattr(tabs, "DEFAULT_HIDDEN", tuple(s for s in tabs.DEFAULT_HIDDEN if s != "gutenberg"))


@pytest.fixture(autouse=True)
def no_home_library(monkeypatch):
    """The Library tab must not index the developer's own folders."""
    from lectern import holdings

    monkeypatch.setattr(holdings, "current_settings", lambda: holdings.Settings())


@pytest.fixture(autouse=True)
def no_real_browsers(tmp_path, monkeypatch):
    """Browsers' data is looked for in an empty home; none of them runs; no keychain."""
    from lectern import browsers, websearch

    monkeypatch.setattr(browsers, "HOME", tmp_path / "browser-home")
    monkeypatch.setattr(browsers, "is_running", lambda browser: False)
    monkeypatch.setattr(browsers, "_cache", {})
    monkeypatch.setattr(websearch, "get_key", lambda engine: None)
    monkeypatch.setattr(websearch, "MIN_INTERVAL", 0.0)


@pytest.fixture(autouse=True)
def no_image_keys(monkeypatch):
    """The image sources' keys are never looked for in the developer's keychain."""
    from lectern import images

    monkeypatch.setattr(images, "has_key", lambda source: False)
    monkeypatch.setattr(images, "get_key", lambda source: None)
    monkeypatch.setattr(images, "settings", images.Settings())


@pytest.fixture(autouse=True)
def no_feed_home(monkeypatch):
    """Most tests start on the lists; the Feed's own tests switch it back on."""
    from lectern import feedscreen

    monkeypatch.setattr(feedscreen, "ENABLED", False)


@pytest.fixture(autouse=True)
def no_yt_dlp(monkeypatch):
    """YouTube stays out of Music & video unless a test finds yt-dlp for it."""
    from lectern import mediasources

    monkeypatch.setattr(mediasources, "_which", lambda name: None)
    mediasources.register_youtube(False)
    yield
    mediasources.register_youtube(False)
