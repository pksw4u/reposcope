# Planted bugs (ground truth)

## B01 - auth bypass (critical)

`fastapi/security/oauth2.py:538-544`

Bearer check inverted: a request with NO Authorization header is let through (returns empty param) instead of raising 401.

## B02 - parsing bug (medium)

`fastapi/security/oauth2.py:157-157`

OAuth2 scopes are space-separated per RFC 6749; splitting on comma mangles multi-scope strings.

## B03 - parsing bug (medium)

`fastapi/security/utils.py:6-7`

Authorization param no longer stripped and scheme no longer cleaned: trailing whitespace leaks into bearer tokens.

## B04 - off-by-one (medium)

`fastapi/utils.py:40-40`

Status 200 is treated like 1xx: bodies are disallowed for it.

## B05 - data loss (medium)

`fastapi/utils.py:116-116`

deep_dict_update overwrites list values instead of concatenating: existing entries are silently dropped.

## B06 - contract break (medium)

`fastapi/exception_handlers.py:23-26`

Validation errors return 400 instead of the documented 422.

## B07 - deadlock risk (high)

`fastapi/concurrency.py:43-45`

Dropped limiter=exit_limiter on the exception path: __exit__ can wait for worker capacity that is already exhausted (the comment above explains exactly why this must not happen).

## B08 - off-by-one (medium)

`fastapi/background.py:65-65`

The last background task is silently never awaited.
