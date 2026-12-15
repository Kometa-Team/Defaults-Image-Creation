"""Resolve a browser's current Discord authority through Logscan."""

from http.client import HTTPException
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LogscanIdentity:
    def __init__(self, origin):
        try:
            url = urlsplit(origin)
            port = url.port
        except ValueError:
            raise ValueError('Set POSTER_LOGSCAN_ORIGIN to the HTTPS origin') from None
        if (url.scheme != 'https' or not url.hostname or port not in (None, 443)
                or url.username is not None or url.password is not None or url.path not in ('', '/')
                or url.query or url.fragment or not re.fullmatch(r'[A-Za-z0-9.:-]+', url.netloc)):
            raise ValueError('Set POSTER_LOGSCAN_ORIGIN to the HTTPS origin')
        self.endpoint = 'https://' + url.netloc + '/api/poster-studio/actor'
        self.client = build_opener(ProxyHandler({}), NoRedirect())

    def actor(self, cookie):
        if not cookie or not re.fullmatch(r'[A-Za-z0-9._-]{1,4096}', cookie):
            return 401, None
        request = Request(self.endpoint, headers={'Cookie': 'session=' + cookie, 'Accept': 'application/json'})
        try:
            with self.client.open(request, timeout=10) as response:
                if response.status != 200 or response.headers.get_content_type() != 'application/json':
                    return 503, None
                data = response.read(4097)
            member = json.loads(data) if len(data) <= 4096 else None
        except HTTPError as error:
            error.close()
            return (error.code if error.code in {401, 403} else 503), None
        except (URLError, OSError, HTTPException, ValueError):
            return 503, None
        if (not isinstance(member, dict) or set(member) != {'id', 'name', 'maintainer'}
                or not isinstance(member['id'], str) or not re.fullmatch(r'[0-9]{1,20}', member['id'])
                or not isinstance(member['name'], str) or not 1 <= len(member['name']) <= 128
                or type(member['maintainer']) is not bool):
            return 503, None
        return 200, member
