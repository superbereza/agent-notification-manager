"""Send one message to a remote agent over A2A 1.x (JSON-RPC binding). https://a2a-protocol.org"""
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

TIMEOUT, LIMIT = 30, 1_000_000
BAD = ("TASK_STATE_FAILED", "TASK_STATE_REJECTED", "TASK_STATE_CANCELED", "TASK_STATE_AUTH_REQUIRED")


class Refused(Exception):
    """An error whose text is ours and safe to show."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):     # a redirect would carry the token to another place
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _call(url, token, body=None):
    headers = {"A2A-Version": "1.0", "Accept": "application/json", "User-Agent": "agent-notification-manager"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    with _opener.open(urllib.request.Request(url, body, headers), timeout=TIMEOUT) as r:
        d = json.loads(r.read(LIMIT))
    if not isinstance(d, dict):
        raise Refused("unexpected answer")
    return d


def _origin(url):
    u = urlsplit(url)
    return u.scheme, u.hostname, u.port or {"https": 443, "http": 80}.get(u.scheme)


def _interface(card):
    for i in card.get("supportedInterfaces") or []:
        if i.get("protocolBinding") == "JSONRPC" and str(i.get("protocolVersion", "")).split(".")[0] == "1":
            return i
    raise Refused("the agent has no JSON-RPC interface of A2A 1.x")


def send(peer, text, message_id):
    """→ '' or the error. message_id is the same on retries, so the agent can drop a duplicate."""
    try:
        token = ""
        if peer.token_file:
            try:
                with open(os.path.expanduser(peer.token_file)) as f:
                    token = f.read().strip()
            except (OSError, UnicodeDecodeError):
                raise Refused(f"can't read the token file {peer.token_file}") from None
            if not re.fullmatch(r"[\x21-\x7e]+", token):
                raise Refused(f"{peer.token_file} must hold one token and nothing else")
        card_url = peer.url if peer.url.endswith(".json") else urljoin(peer.url, "/.well-known/agent-card.json")
        face = _interface(_call(card_url, token))
        if _origin(face["url"]) != _origin(card_url):
            raise Refused(f"its card points to another host ({urlsplit(face['url']).hostname}); set url to that host's card")
        message = {"messageId": message_id, "role": "ROLE_USER", "parts": [{"text": text}]}
        if peer.context:
            message["contextId"] = peer.context
        params = {"message": message, "configuration": {"returnImmediately": True}}
        if face.get("tenant"):
            params["tenant"] = face["tenant"]
        d = _call(face["url"], token, {"jsonrpc": "2.0", "id": message_id, "method": "SendMessage", "params": params})
        if d.get("error"):
            e = d["error"]
            raise Refused(str(e.get("message") if isinstance(e, dict) else e)[:300])
        result = d.get("result") or {}
        if not ("task" in result or "message" in result):
            raise Refused("unexpected answer")
        state = result.get("task", {}).get("status", {}).get("state", "")
        if state in BAD:
            raise Refused(f"the agent answered {state}")
        return ""
    except urllib.error.HTTPError as e:
        return f"a2a: HTTP {e.code}"
    except Refused as e:
        return f"a2a: {e}"
    except urllib.error.URLError as e:
        return f"a2a: {e.reason}"
    except Exception as e:              # wrong shapes, bad JSON: not delivered; the text could quote the token
        return f"a2a: {type(e).__name__}"
