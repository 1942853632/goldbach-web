"""IPv4/IPv6 regional IP lookup helpers backed by APNIC delegation tables."""
import bisect
from functools import lru_cache
import ipaddress
from pathlib import Path


def _china_delegations(text):
    for line in text.splitlines():
        fields = line.split("|")
        if len(fields) < 7 or fields[1] != "CN" or fields[6] not in {"allocated", "assigned"}:
            continue
        if fields[2] in {"ipv4", "ipv6"}:
            yield fields[2], fields[3], fields[4]


def _ipv4_bounds(start, size):
    first = ipaddress.IPv4Address(start)
    last = first + int(size) - 1
    if last < first:
        raise ValueError("last IP address must be greater than first")
    return first, last


def china_networks(apnic_path: Path):
    for kind, start, size in _china_delegations(apnic_path.read_text(encoding="utf-8")):
        if kind == "ipv4":
            yield from ipaddress.summarize_address_range(*_ipv4_bounds(start, size))
        else:
            yield ipaddress.IPv6Network(f"{start}/{size}")


def china_ip_ranges(apnic_path: Path):
    # Re-read the release asset on promotion. Only identical content may reuse
    # a standby parse. Values are immutable tuples, callers own the mapping.
    return _parse_ranges(apnic_path.read_text(encoding="utf-8")).copy()


@lru_cache(maxsize=1)
def _parse_ranges(text):
    """Keep each IPv4 allocation as one interval, even across CIDR boundaries."""
    by_version = {4: [], 6: []}
    for kind, start, size in _china_delegations(text):
        if kind == "ipv4":
            first, last = _ipv4_bounds(start, size)
        else:
            network = ipaddress.IPv6Network(f"{start}/{size}")
            first, last = network.network_address, network.broadcast_address
        by_version[first.version].append((int(first), int(last)))
    return _merge_ip_ranges(by_version)


def build_ip_ranges(networks):
    by_version = {4: [], 6: []}
    for net in networks:
        by_version[net.version].append((int(net.network_address), int(net.broadcast_address)))
    return _merge_ip_ranges(by_version)


def _merge_ip_ranges(by_version):
    result = {}
    for version, spans in by_version.items():
        spans.sort()
        merged = []
        for start, end in spans:
            if merged and start <= merged[-1][1] + 1:
                if end > merged[-1][1]:
                    merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
        result[version] = (tuple(s for s, _ in merged), tuple(e for _, e in merged))
    return result


def is_ip_in_ranges(addr, ip_ranges):
    starts, ends = ip_ranges[addr.version]
    value = int(addr)
    idx = bisect.bisect_right(starts, value) - 1
    return idx >= 0 and value <= ends[idx]
