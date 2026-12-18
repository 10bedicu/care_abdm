import ipaddress
import socket
from urllib.parse import urlsplit

from abdm.service.helper import ABDMAPIException


def validated_push_url(url: str) -> str:
    """The data push URL an HIU asked for, if it is an https URL on a public host.

    ponytail: resolves once here and requests resolves again, so a host that
    changes its DNS answer in between is not caught; pin the resolved address on
    the connection if that matters.
    """
    parts = urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname:
        raise ABDMAPIException(detail="The data push URL must be an https URL")

    try:
        addresses = {
            info[4][0]
            for info in socket.getaddrinfo(parts.hostname, parts.port or 443)
        }
    except (socket.gaierror, UnicodeError) as error:
        raise ABDMAPIException(
            detail="The data push URL's host could not be resolved"
        ) from error

    for address in addresses:
        if not ipaddress.ip_address(address.split("%")[0]).is_global:
            raise ABDMAPIException(
                detail="The data push URL must point at a public host"
            )

    return url
