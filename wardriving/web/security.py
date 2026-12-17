"""Local host/origin protections and an actual streamed request-body limit."""
import hmac
import re
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.responses import JSONResponse

COOKIE = 'wardriving_csrf'
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}\Z')


class BodyTooLarge(Exception):
    pass


class LocalSecurityMiddleware:
    def __init__(self, app, max_body_bytes, tile_origin=None):
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.tile_origin = tile_origin

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = {}
        for key, value in scope.get('headers', []):
            headers.setdefault(key.lower(), []).append(value.decode('latin-1'))
        hosts = headers.get(b'host', [])
        try:
            if len(hosts) != 1:
                raise ValueError
            host = hosts[0]
            parsed = urlsplit('http://' + host)
            _ = parsed.port  # validates malformed/out-of-range ports
            if (parsed.hostname not in ('localhost', '127.0.0.1', '::1') or
                    parsed.username is not None or parsed.password is not None or
                    parsed.path or parsed.query or parsed.fragment or host.endswith(':')):
                raise ValueError
        except ValueError:
            return await JSONResponse({'error': 'host', 'message': 'Local host required'}, 400)(scope, receive, send)
        unsafe = scope['method'] not in ('GET', 'HEAD', 'OPTIONS')
        origins = headers.get(b'origin', [])
        if unsafe and (len(origins) > 1 or (origins and origins[0] != f"{scope['scheme']}://{host}") or
                       headers.get(b'sec-fetch-site', [''])[0] == 'cross-site'):
            return await JSONResponse({'error': 'origin', 'message': 'Same-origin write required'}, 403)(scope, receive, send)
        lengths = headers.get(b'content-length', [])
        try:
            if len(lengths) > 1 or (lengths and int(lengths[0]) < 0):
                raise ValueError
            if lengths and int(lengths[0]) > self.max_body_bytes:
                return await JSONResponse({'error': 'too_large', 'message': 'Request exceeds byte limit'}, 413)(scope, receive, send)
        except ValueError:
            return await JSONResponse({'error': 'request', 'message': 'Invalid content length'}, 400)(scope, receive, send)
        seen = 0
        started = False

        async def limited_receive():
            nonlocal seen
            message = await receive()
            if message['type'] == 'http.request':
                seen += len(message.get('body', b''))
                if seen > self.max_body_bytes:
                    raise BodyTooLarge
            return message

        async def safe_send(message):
            nonlocal started
            if message['type'] == 'http.response.start':
                started = True
                is_map = scope['path'] == '/map'
                images = "'self' data:" + (f' {self.tile_origin}' if is_map and self.tile_origin else '')
                policy = ("default-src 'self'; script-src 'self'; style-src 'self'; "
                          f"img-src {images}; object-src 'none'; base-uri 'none'; "
                          "frame-ancestors 'none'; form-action 'self'")
                message.setdefault('headers', []).extend([
                    (b'cache-control', b'no-store'),
                    (b'x-content-type-options', b'nosniff'),
                    # OSM requires a usable Referer; send origin, never private filters.
                    (b'referrer-policy', b'strict-origin-when-cross-origin' if is_map else b'same-origin'),
                    (b'content-security-policy', policy.encode('ascii')),
                ])
            await send(message)
        try:
            await self.app(scope, limited_receive, safe_send)
        except BodyTooLarge:
            if started:
                raise
            await JSONResponse({'error': 'too_large', 'message': 'Request exceeds byte limit'}, 413)(scope, receive, safe_send)


def csrf_token(request):
    token = request.cookies.get(COOKIE, '')
    return token if TOKEN.fullmatch(token) else secrets.token_urlsafe(32)


def set_csrf_cookie(response, request, token):
    response.set_cookie(COOKIE, token, httponly=True, samesite='strict',
                        secure=request.url.scheme == 'https', path='/')


def verify_csrf(request, form):
    cookie = request.cookies.get(COOKIE, '')
    header = request.headers.get('x-csrf-token')
    submitted = header if header is not None else form.get('csrf_token', '')
    if (not isinstance(submitted, str) or not TOKEN.fullmatch(cookie) or
            not TOKEN.fullmatch(submitted) or not hmac.compare_digest(cookie, submitted)):
        raise HTTPException(403, 'A valid same-origin CSRF token is required')
