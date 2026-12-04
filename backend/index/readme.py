"""README rendering at upload (D35): Markdown (GFM / CommonMark), reStructuredText or plain text, sanitized."""

import logging
from email.message import Message

from readme_renderer import markdown, rst, txt

logger = logging.getLogger(__name__)


def render(description: str | None, content_type: str | None) -> str | None:
  """Render a project description to sanitized HTML.

  As on pypi.org, a missing content type means reStructuredText; a description that fails to render is shown as
  plain text (the upload is not refused).

  Args:
    description: The description (README) from the core metadata.
    content_type: Its Description-Content-Type, e.g. `text/markdown; variant=GFM`.

  Returns:
    The HTML, or None without a description.
  """
  if description is None or not description.strip():
    return None
  message = Message()
  message['content-type'] = content_type or 'text/x-rst'
  media_type = message.get_content_type()
  try:
    if media_type == 'text/markdown':
      variant = message.get_param('variant') or 'GFM'
      rendered = markdown.render(description, variant=str(variant) if str(variant) in {'GFM', 'CommonMark'} else 'GFM')
    elif media_type == 'text/x-rst':
      rendered = rst.render(description)
    else:
      rendered = None
  except Exception:  # a broken README must never fail an upload
    logger.warning('README rendering failed; falling back to plain text', exc_info=True)
    rendered = None
  return rendered if rendered is not None else txt.render(description)
