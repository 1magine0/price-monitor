"""Завантаження сторінок: повтори при збоях, тайм-аути, robots.txt, захист від локальних адрес."""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """Сторінку не вдалося отримати; текст зрозумілий користувачу."""


def validate_url(url: str, allow_local: bool = False) -> str:
    """Перевіряє посилання від користувача і повертає його без зайвого (#якір, пробіли)."""
    url = url.strip().strip("<>")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Це не схоже на посилання на сторінку товару (потрібно http:// або https://)")
    if not allow_local and _is_private_host(parts.hostname):
        # інакше через бота можна було б «заглянути» в локальну мережу сервера
        raise FetchError("Локальні та внутрішні адреси не відстежую")
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def _is_private_host(host: str) -> bool:
    if host in ("localhost",) or host.endswith(".local") or host.endswith(".localhost"):
        return True
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except (socket.gaierror, UnicodeError):
        return False  # не резолвиться — далі буде звичайна помилка завантаження
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            return True
    return False


class Fetcher:
    def __init__(self, user_agent: str, timeout: float = 20, delay: float = 0,
                 respect_robots: bool = True, retries: int = 2):
        self.timeout = timeout
        self.delay = delay
        self.respect_robots = respect_robots
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
        })
        retry = Retry(total=retries, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=("GET",), respect_retry_after_header=True,
                      raise_on_status=False)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self._robots: dict[str, tuple[RobotFileParser | None, float]] = {}
        self._last_request: dict[str, float] = {}
        self._lock = threading.Lock()

    # ---------- robots.txt ----------
    def allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            cached = self._robots.get(origin)
        if not cached or time.monotonic() - cached[1] > 6 * 3600:  # оновлюємо раз на 6 годин
            parser = self._load_robots(origin)
            cached = (parser, time.monotonic())
            with self._lock:
                self._robots[origin] = cached
        parser = cached[0]
        return True if parser is None else parser.can_fetch(self.session.headers["User-Agent"], url)

    def _load_robots(self, origin: str) -> RobotFileParser | None:
        parser = RobotFileParser()
        try:
            resp = self.session.get(f"{origin}/robots.txt", timeout=self.timeout)
        except requests.RequestException as exc:
            log.warning("robots.txt для %s недоступний (%s), вважаю, що обмежень немає", origin, exc)
            return None
        if resp.status_code in (401, 403):
            parser.disallow_all = True
        elif resp.status_code >= 400:
            return None  # немає robots.txt — обмежень немає
        else:
            parser.parse(resp.text.splitlines())
        return parser

    # ---------- сторінки ----------
    def _wait_turn(self, host: str) -> None:
        """Пауза між запитами до одного сайту, щоб не навантажувати його."""
        if not self.delay:
            return
        with self._lock:
            last = self._last_request.get(host, 0.0)
            wait = last + self.delay - time.monotonic()
            self._last_request[host] = max(time.monotonic(), last + self.delay)
        if wait > 0:
            time.sleep(wait)

    def get(self, url: str) -> str:
        if not self.allowed_by_robots(url):
            raise FetchError("Сайт забороняє автоматичний доступ до цієї сторінки (robots.txt)")
        self._wait_turn(urlsplit(url).netloc)
        try:
            resp = self.session.get(url, timeout=self.timeout)
        except requests.Timeout:
            raise FetchError("Сайт не відповів вчасно") from None
        except requests.ConnectionError:
            raise FetchError("Не вдалося з'єднатися з сайтом") from None
        except requests.RequestException as exc:
            raise FetchError(f"Помилка завантаження: {exc.__class__.__name__}") from None
        if resp.status_code == 404:
            raise FetchError("Сторінку не знайдено (404) — можливо, товар прибрали з сайту")
        if resp.status_code in (401, 403):
            raise FetchError(f"Сайт відмовив у доступі ({resp.status_code})")
        if resp.status_code >= 400:
            raise FetchError(f"Сайт повернув помилку {resp.status_code}")
        if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
            resp.encoding = resp.apparent_encoding  # інакше кирилиця перетвориться на «ÐŸ…»
        return resp.text
