"""Keep market requests inside one run's date boundary and memory budget."""

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from threading import Lock

_current = ContextVar("market_request_scope", default=None)


class RequestCache:
    """Cache only successful text responses and coalesce concurrent lookups."""

    def __init__(self):
        self._locks = [Lock() for _ in range(32)]
        self._values = OrderedDict()
        self._guard = Lock()

    def fetch(self, key, request, meter):
        with self._locks[hash(key) % len(self._locks)]:
            with self._guard:
                if key in self._values:
                    meter.increment("cache_hits")
                    self._values.move_to_end(key)
                    return self._values[key]
            result = request()
            if (isinstance(result, str) and len(result) <= 65536 and result.strip()
                    and not result.lstrip().lower().startswith(
                        ("no_data", "data_unavailable", "error", "no data", "unavailable", "<"))):
                with self._guard:
                    self._values[key] = result
                    if len(self._values) > 64:
                        self._values.popitem(last=False)
            return result


@contextmanager
def request_scope(trade_date, cache, meter):
    """Propagated by LangChain to each tool worker, reset on failure too."""
    token = _current.set((date.fromisoformat(str(trade_date)), cache, meter))
    try:
        yield
    finally:
        _current.reset(token)


def within_window(requested):
    scope = _current.get()
    if scope is None:
        return True
    try:
        return date.fromisoformat(str(requested)) <= min(scope[0], date.today())
    except ValueError:
        return False


# Only methods with a verifiable upper bound can run in historical mode.
_BOUNDS = {
    "get_stock_data": (2, "end_date"),
    "get_indicators": (2, "curr_date"),
    "get_news": (2, "end_date"),
    "get_global_news": (0, "curr_date"),
}


def request_allowed(method, args, kwargs):
    scope = _current.get()
    if scope is None:
        return True
    if method not in _BOUNDS:
        index = {
            "get_fundamentals": 1, "get_macro_indicators": 1, "get_balance_sheet": 2,
            "get_cashflow": 2, "get_income_statement": 2,
        }.get(method)
        requested = args[index] if index is not None and len(args) > index else kwargs.get("curr_date")
        return scope[0] == date.today() and requested in (None, scope[0].isoformat())
    index, field = _BOUNDS[method]
    return within_window(args[index] if len(args) > index else kwargs.get(field))


def vendor_request(method, vendor, impl, args, kwargs, *, fallback):
    scope = _current.get()
    if scope is None:
        return impl(*args, **kwargs)
    _, cache, meter = scope

    def request():
        meter.increment("vendor_calls")
        if fallback:
            meter.increment("vendor_fallbacks")
        return impl(*args, **kwargs)

    if cache is None:
        return request()
    key = (vendor, method, args, tuple(sorted(kwargs.items())))
    try:
        hash(key)
    except TypeError:
        return request()
    return cache.fetch(key, request, meter)
