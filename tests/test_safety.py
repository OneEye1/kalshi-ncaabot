"""Safety tests: the project must be structurally incapable of trading.

These are the most important tests in the repository. Do not weaken them.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import httpx
import pytest

from ncaabot.config import Settings
from ncaabot.marketdata.guard import (
    ForbiddenRequestError,
    GuardedTransport,
    check_request,
    is_allowed_path,
    validate_base_url,
)
from ncaabot.marketdata.kalshi_public import KalshiPublicClient

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "ncaabot"
BASE = "https://external-api.kalshi.com/trade-api/v2"
T = "KXNCAAMBGAME-26DEC22USWUNT-UNT"


def _ok(_req: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={})


# --- path allow-list ------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/exchange/status",
        "/series",
        "/series/KXNCAAMBGAME",
        f"/series/KXNCAAMBGAME/markets/{T}/candlesticks",
        "/events",
        "/events/KXNCAAMBGAME-26DEC22USWUNT",
        "/markets",
        f"/markets/{T}",
        f"/markets/{T}/orderbook",
        "/markets/trades",
        "/historical/cutoff",
        "/historical/markets",
        f"/historical/markets/{T}",
        f"/historical/markets/{T}/candlesticks",
        "/historical/trades",
    ],
)
def test_public_market_data_paths_allowed(path: str) -> None:
    assert is_allowed_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "/portfolio/balance",
        "/portfolio/orders",
        "/portfolio/positions",
        "/portfolio/fills",
        "/portfolio/settlements",
        "/portfolio/orders/batched",
        "/portfolio/order_groups",
        "/api_keys",
        "/communications/rfqs",
        f"/markets/{T}/orders",
        "/markets/../portfolio/balance",
        "/historical/orders",
        "/historical/fills",
        "/exchange/schedule/../../portfolio",
        "/series/kxncaambgame",  # lower-case tickers are not valid Kalshi tickers
        "/markets/ABC/orderbook/extra",
        "",
        "/",
    ],
)
def test_account_and_trading_paths_rejected(path: str) -> None:
    assert not is_allowed_path(path)


# --- transport guard ------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
def test_non_get_methods_rejected_even_on_allowed_path(method: str) -> None:
    with pytest.raises(ForbiddenRequestError):
        check_request(httpx.Request(method, f"{BASE}/markets"))


@pytest.mark.parametrize(
    "url",
    [
        "https://demo-api.kalshi.co/trade-api/v2/markets",
        "https://api.kalshi.com/trade-api/v2/markets",
        "https://evil.example.com/trade-api/v2/markets",
        "http://external-api.kalshi.com/trade-api/v2/markets",
        "https://external-api.kalshi.com/trade-api/v1/markets",
        "https://external-api.kalshi.com/markets",
        "https://user:pw@external-api.kalshi.com/trade-api/v2/markets",
    ],
)
def test_wrong_host_scheme_or_prefix_rejected(url: str) -> None:
    with pytest.raises(ForbiddenRequestError):
        check_request(httpx.Request("GET", url))


@pytest.mark.parametrize(
    "header",
    ["Authorization", "KALSHI-ACCESS-KEY", "KALSHI-ACCESS-SIGNATURE", "Cookie", "X-API-Key"],
)
def test_auth_headers_rejected(header: str) -> None:
    with pytest.raises(ForbiddenRequestError):
        check_request(httpx.Request("GET", f"{BASE}/markets", headers={header: "x"}))


def test_request_body_rejected() -> None:
    with pytest.raises(ForbiddenRequestError):
        check_request(httpx.Request("GET", f"{BASE}/markets", content=b"{}"))


def test_guard_blocks_direct_use_of_underlying_http_client() -> None:
    """Even bypassing the client's methods, the transport refuses writes and account paths."""
    calls: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(200, json={})

    client = KalshiPublicClient(transport=httpx.MockTransport(handler))
    raw = client._http
    with pytest.raises(ForbiddenRequestError):
        raw.post("/portfolio/orders", json={"ticker": T, "count": 1})
    with pytest.raises(ForbiddenRequestError):
        raw.post("/markets", json={})
    with pytest.raises(ForbiddenRequestError):
        raw.delete("/portfolio/orders/abc")
    with pytest.raises(ForbiddenRequestError):
        raw.get("/portfolio/balance")
    with pytest.raises(ForbiddenRequestError):
        raw.get("https://demo-api.kalshi.co/trade-api/v2/markets")
    assert calls == []  # nothing ever reached the network layer
    raw.get("/markets")
    assert len(calls) == 1
    client.close()


def test_guarded_transport_wraps_default_transport() -> None:
    t = GuardedTransport()
    with pytest.raises(ForbiddenRequestError):
        t.handle_request(httpx.Request("POST", f"{BASE}/portfolio/orders"))
    t.close()


# --- base URL / settings --------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://demo-api.kalshi.co/trade-api/v2",
        "http://external-api.kalshi.com/trade-api/v2",
        "https://external-api.kalshi.com/trade-api/v2/portfolio",
        "https://external-api.kalshi.com",
        "https://localhost/trade-api/v2",
    ],
)
def test_base_url_must_be_allow_listed(url: str) -> None:
    with pytest.raises(ForbiddenRequestError):
        validate_base_url(url)
    with pytest.raises(ForbiddenRequestError):
        KalshiPublicClient(url)
    with pytest.raises((ForbiddenRequestError, ValueError)):
        Settings(kalshi_base_url=url, _env_file=None)


def test_invalid_tickers_rejected_before_any_request(make_client) -> None:
    client = make_client(_ok)
    for bad in ["../portfolio", "abc", "X/Y", "", "A B"]:
        with pytest.raises(ValueError):
            client.get_market(bad)


# --- the client's public surface ------------------------------------------------

FORBIDDEN_NAME = re.compile(
    r"(order|portfolio|position|fill|balance|cancel|amend|decrease|buy|sell|trade_|submit|sign|"
    r"post|put|delete|patch|login|auth|key|credential|secret)",
    re.IGNORECASE,
)


def test_client_exposes_only_read_methods() -> None:
    public = [n for n in dir(KalshiPublicClient) if not n.startswith("_")]
    allowed_prefixes = ("get_", "iter_")
    allowed_other = {"close", "from_settings", "base_url"}
    for name in public:
        assert name.startswith(allowed_prefixes) or name in allowed_other, name
        if name in {"get_orderbook"}:  # order *book* is market data
            continue
        assert not FORBIDDEN_NAME.search(name), name


# --- static scan of the whole source tree --------------------------------------

STATIC_FORBIDDEN = [
    r"/portfolio",
    r"KALSHI-ACCESS-(KEY|SIGNATURE|TIMESTAMP)",
    r"\bcryptography\b",
    r"\bfrom\s+Crypto\b",
    r"\brsa\b",
    r"PRIVATE KEY",
    r"\bcreate_order\b",
    r"\bplace_order\b",
    r"\bcancel_order\b",
    r"\.(post|put|delete|patch)\(",
    r"demo-api\.kalshi",
]
# The guard and its docs legitimately mention some words in deny-lists.
STATIC_EXEMPT = {SRC / "marketdata" / "guard.py"}


def test_no_trading_or_signing_code_in_package() -> None:
    files = [p for p in SRC.rglob("*.py") if p not in STATIC_EXEMPT]
    assert files, "source tree not found"
    offenders = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pat in STATIC_FORBIDDEN:
            if re.search(pat, text):
                offenders.append(f"{path.relative_to(ROOT)}: {pat}")
    assert offenders == []


def test_guard_module_has_no_write_capability() -> None:
    text = (SRC / "marketdata" / "guard.py").read_text(encoding="utf-8")
    assert not re.search(r"\.(post|put|delete|patch)\(", text)
    assert not re.search(r"KALSHI-ACCESS-(KEY|SIGNATURE|TIMESTAMP)", text)


def test_no_crypto_or_exchange_sdk_dependencies() -> None:
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = meta["project"]["dependencies"] + sum(
        meta["project"].get("optional-dependencies", {}).values(), []
    )
    names = " ".join(deps).lower()
    for bad in ("cryptography", "pycryptodome", "kalshi", "rsa", "ccxt"):
        assert bad not in names, bad


def test_env_example_has_no_kalshi_credentials() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8").upper()
    for line in text.splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0]
        assert not (
            "KALSHI" in key and any(w in key for w in ("KEY", "SECRET", "PASSWORD", "TOKEN"))
        ), key


def test_paper_trading_code_has_no_network_access_of_its_own() -> None:
    """The paper engine, simulator, ledger and trading rules may reach Kalshi only through
    KalshiPublicClient (GET-only, allow-listed). No HTTP libraries, sockets or other venues."""
    pkgs = [SRC / "paper", SRC / "trading", SRC / "backtest"]
    files = [p for d in pkgs for p in d.rglob("*.py")]
    assert files
    banned = r"\b(import|from)\s+(httpx|requests|urllib|http\.client|socket|aiohttp|websockets)\b"
    offenders = [
        str(p.relative_to(ROOT)) for p in files if re.search(banned, p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_dashboard_never_calls_external_services() -> None:
    """The dashboard reads the local DB and writes only control rows and the local config.
    It must not import the Kalshi client, the paper engine (which fetches books) or any
    HTTP/socket library, and it must bind to localhost only."""
    files = list((SRC / "dashboard").rglob("*.py"))
    assert files
    banned = (
        r"\b(import|from)\s+(httpx|requests|urllib|http\.client|socket|aiohttp|websockets)\b"
        r"|kalshi_public|KalshiPublicClient|paper\.engine|PaperEngine"
    )
    offenders = [
        str(p.relative_to(ROOT)) for p in files if re.search(banned, p.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    cfg = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    assert 'address = "127.0.0.1"' in cfg and "gatherUsageStats = false" in cfg
    assert 'toolbarMode = "viewer"' in cfg  # no "Deploy" (publish) button
    cli = (SRC / "cli.py").read_text(encoding="utf-8")
    assert re.search(r'"--server\.address",\s*"127\.0\.0\.1"', cli)


# --- structural verification: where network access can exist at all ------------------

NETWORK_MODULES = {
    "httpx",
    "requests",
    "urllib",
    "urllib3",
    "http",
    "socket",
    "ssl",
    "aiohttp",
    "websockets",
    "websocket",
    "ftplib",
    "smtplib",
    "telnetlib",
    "subprocess",
    "grpc",
}
# The only modules allowed to import any of the above, and what they may import.
NETWORK_ALLOWED = {
    "marketdata/guard.py": {"httpx", "urllib"},  # the GET-only allow-list transport
    "marketdata/kalshi_public.py": {"httpx"},  # read-only Kalshi client (uses the guard)
    "data/http.py": {"httpx"},  # GET-only ESPN/sportsdataverse helper (no Kalshi hosts)
    "cli.py": {"subprocess"},  # launches the local Streamlit dashboard
}


def _top_level_imports(path) -> set[str]:
    import ast

    mods: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            mods.add("<dynamic import>")
    return mods


def test_network_access_is_confined_to_known_modules() -> None:
    """Parse every module: network-capable imports exist only where listed above, so
    every outbound request goes through either the guarded Kalshi client or the GET-only
    provider helper. Dynamic imports are not allowed anywhere."""
    seen = {}
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        mods = _top_level_imports(path)
        assert "<dynamic import>" not in mods, rel
        net = mods & NETWORK_MODULES
        if net:
            seen[rel] = net
    for rel, net in seen.items():
        assert rel in NETWORK_ALLOWED and net <= NETWORK_ALLOWED[rel], (rel, net)


def test_provider_http_refuses_kalshi() -> None:
    from ncaabot.data.http import ProviderHttp

    with pytest.raises(PermissionError):
        ProviderHttp(frozenset({"api.elections.kalshi.com"}))
    with pytest.raises(PermissionError):
        ProviderHttp(
            frozenset({"site.api.espn.com"}),
            follow_redirect_hosts=frozenset({"trading-api.kalshi.com"}),
        )
    from ncaabot.data.providers.espn import ESPN_HOSTS
    from ncaabot.data.providers.sdv import SDV_HOSTS, SDV_REDIRECT_HOSTS

    for h in ESPN_HOSTS | SDV_HOSTS | SDV_REDIRECT_HOSTS:
        assert "kalshi" not in h


def test_no_exchange_sdk_or_crypto_installed() -> None:
    """Check the installed environment (incl. transitive deps), not just pyproject."""
    from importlib.metadata import distributions

    names = {(d.metadata["Name"] or "").lower() for d in distributions()}
    for bad in (
        "kalshi",
        "kalshi-python",
        "ccxt",
        "pycryptodome",
        "pycryptodomex",
        "cryptography",
        "rsa",
        "web3",
    ):
        assert bad not in names, f"{bad} is installed: review why before allowing it"
    assert not any("kalshi" in n for n in names)


def test_allow_list_has_no_account_or_trading_endpoint() -> None:
    """Inspect the guard's actual allow-list objects."""
    from ncaabot.marketdata import guard

    assert guard.ALLOWED_METHODS == frozenset({"GET"})
    assert all(h.endswith(".kalshi.com") and "demo" not in h for h in guard.ALLOWED_HOSTS)
    for pat in guard.ALLOWED_PATH_PATTERNS:
        segments = {s for s in pat.pattern.split("/") if s and "{" not in s and "[" not in s}
        assert not segments & guard.FORBIDDEN_SEGMENTS, pat.pattern
    for seg in ("portfolio", "orders", "order", "balance", "positions", "fills"):
        assert seg in guard.FORBIDDEN_SEGMENTS
