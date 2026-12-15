from .base import FormatProbe
from . import netstumbler_text

PROBE_BYTES = 65536


def detect(prefix: bytes) -> FormatProbe:
    prefix = prefix[:PROBE_BYTES]
    if prefix.startswith(b'NetS') or b'\x00' in prefix:
        return FormatProbe('binary_unknown', 0.0, None, False,
                           'Binary logs, including NS1, are unsupported; export text first')
    probe = netstumbler_text.sniff(prefix)
    if probe.supported:
        return probe
    return FormatProbe('unknown', 0.0, None, False, 'Unrecognized scan format')


def parse_file(path, options=None, format_id=None):
    """Open a local file, validate its content, then stream parser events."""
    from .base import ParseIssue
    with open(path, 'rb') as stream:
        probe = detect(stream.read(PROBE_BYTES))
        stream.seek(0)
        if not probe.supported or format_id not in (None, probe.adapter_id):
            yield ParseIssue('error', 'unsupported_format', None,
                             probe.reason or 'Requested format does not match content', True)
            return
        yield from netstumbler_text.parse(stream, options)
