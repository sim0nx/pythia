"""Content negotiation of the Simple API (Accept with q-values, `?format=`)."""

JSON_V1 = 'application/vnd.pypi.simple.v1+json'
HTML_V1 = 'application/vnd.pypi.simple.v1+html'
TEXT_HTML = 'text/html'
# preference on ties: JSON first
SUPPORTED = (JSON_V1, HTML_V1, TEXT_HTML)
ALIASES = {
  'application/vnd.pypi.simple.latest+json': JSON_V1,
  'application/vnd.pypi.simple.latest+html': HTML_V1,
}


def _parse_accept(header: str) -> list[tuple[str, float]]:
  ranges = []
  for item in header.split(','):
    media_range, *params = (part.strip() for part in item.split(';'))
    if not media_range:
      continue
    quality = 1.0
    for param in params:
      key, _, value = param.partition('=')
      if key.strip().lower() == 'q':
        try:
          quality = min(max(float(value.strip()), 0.0), 1.0)
        except ValueError:
          quality = 0.0
    media_range = media_range.lower()
    ranges.append((ALIASES.get(media_range, media_range), quality))
  return ranges


def _quality(media_type: str, ranges: list[tuple[str, float]]) -> float:
  # the most specific matching range decides (exact > type/* > */*)
  main = media_type.split('/', 1)[0]
  best: tuple[int, float] | None = None
  for media_range, quality in ranges:
    if media_range == media_type:
      specificity = 3
    elif media_range == f'{main}/*':
      specificity = 2
    elif media_range == '*/*':
      specificity = 1
    else:
      continue
    if best is None or specificity > best[0] or (specificity == best[0] and quality > best[1]):
      best = (specificity, quality)
  return best[1] if best is not None else 0.0


def choose(accept: str | None, format_: str | None = None) -> str | None:
  """Pick the response content type.

  Args:
    accept: The Accept header (missing = `*/*`).
    format_: The `?format=` query parameter, which overrides Accept.

  Returns:
    The content type, or None if nothing acceptable is supported (406).
  """
  if format_ is not None:
    wanted = ALIASES.get(format_.strip().lower(), format_.strip().lower())
    return wanted if wanted in SUPPORTED else None
  ranges = _parse_accept(accept if accept is not None and accept.strip() else '*/*')
  best_type, best_quality = None, 0.0
  for media_type in SUPPORTED:
    quality = _quality(media_type, ranges)
    if quality > best_quality:
      best_type, best_quality = media_type, quality
  return best_type
