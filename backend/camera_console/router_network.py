"""Opt-in named-router transport, independent of durable firewall identity.

The host watcher supplies the SAME hostname/address mapping to API and go2rtc.
An address change recreates both consumers, never replays camera commands, and
never rewrites saved destinations, credentials or firewall restoration records.
"""

from dataclasses import replace
from datetime import datetime
import ipaddress
import json
import math
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit


def mdns_hostname(value):
    if not isinstance(value, str):
        raise ValueError("Invalid mDNS hostname")
    value = value.lower().removesuffix(".")
    if re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local", value) is None:
        raise ValueError("Use one explicit hostname ending in .local")
    return value


def private_ipv4(value):
    if not isinstance(value, str):
        raise ValueError("Invalid router address")
    address = ipaddress.IPv4Address(value)
    if not any(address in ipaddress.IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Router discovery requires an RFC1918 IPv4 address")
    return str(address)


def named_url(value, hostname):
    """Change only a credential-free URL's host, retaining scheme/port/path."""
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https", "rtsp"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid router transport origin")
    authority = mdns_hostname(hostname) + (f":{parsed.port}" if parsed.port is not None else "")
    return urlunsplit((parsed.scheme, authority, parsed.path, parsed.query, parsed.fragment))


def observation_time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            raise ValueError("Naive monitor time")
        return value.timestamp()
    return value



class RouterNetwork:
    def __init__(self, settings):
        self.hostname = getattr(settings, "router_hostname", "")
        self.active_ipv4 = getattr(settings, "router_resolved_ipv4", "")
        self.source = urlsplit(settings.router_url).hostname
        if self.hostname and not self.source:
            raise ValueError("Named router transport requires a saved router origin")
        self.router_url = named_url(settings.router_url, self.hostname) if self.hostname else None
        self.path = settings.database.parent / "router-discovery.json"

    def url(self, value):
        if self.hostname and value and urlsplit(value).hostname == self.source:
            return named_url(value, self.hostname)
        return value

    def account(self, account):
        if not self.hostname or account is None:
            return account
        return replace(account, rtsp_url=self.url(account.rtsp_url), onvif_url=self.url(account.onvif_url))

    def ready(self):
        # Do not keep sending credentials to an indefinitely cached address when
        # the watcher is stale, ambiguous, or applying a different mapping.
        return not self.hostname or self.status()["state"] == "ready"


    def status(self):
        result = {"enabled": bool(self.hostname), "hostname": self.hostname or None,
                  "active_ipv4": self.active_ipv4 or None, "observed_ipv4": None,
                  "state": "starting" if self.hostname else "disabled", "checked_at": None,
                  "changed_at": None, "router_url": self.router_url,
                  "message": "Waiting for host mDNS monitoring." if self.hostname else "Dynamic router monitoring is not enabled."}
        if not self.hostname:
            return result
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                raw = os.read(fd, 4097)
            finally:
                os.close(fd)
            if len(raw) > 4096:
                raise ValueError
            data = json.loads(raw)
            if type(data.get("version")) is not int or data["version"] != 1 or mdns_hostname(data["hostname"]) != self.hostname:
                raise ValueError
            checked = observation_time(data["checked_at"])
            changed = observation_time(data.get("changed_at"))
            now = time.time()
            if any(type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0 or stamp > now + 30
                   for stamp in (checked, changed) if stamp is not None) or checked is None:
                raise ValueError
            observed = data.get("observed_ipv4")
            if observed is not None:
                observed = private_ipv4(observed)
            state = data["state"]
            if state not in {"ready", "changed", "unavailable", "error"}:
                raise ValueError
            expires = observation_time(data.get("expires_at", checked + 60))
            if type(expires) not in (int, float) or not math.isfinite(expires) or not checked <= expires <= checked + 3600:
                raise ValueError
            if now > expires:
                state = "unavailable"
            elif state == "ready" and observed != self.active_ipv4:
                state = "changed"
            result.update(state=state, checked_at=checked, changed_at=changed, observed_ipv4=observed,
                          message={"ready": "Named router transport is current; verify firewall rules separately.",
                                   "changed": "A router address change is pending consumer recreation.",
                                   "unavailable": "Host mDNS observations are unavailable or stale.",
                                   "error": "Host router monitoring could not apply the transport."}[state])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            result.update(state="error", message="Host router monitoring state could not be verified.")
        return result
