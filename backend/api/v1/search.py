"""Search of local projects (D38), for whoever may read the index."""

import datetime as dt
from typing import Annotated

import fastapi
import pydantic

from backend.api.reader import IndexViewer
from backend.db.engine import DbSession
from backend.db.models import ProjectStatus
from backend.services import search as search_service
from backend.services.search import Order

router = fastapi.APIRouter(tags=['search'])


class SearchHit(pydantic.BaseModel):
  """A matching project.

  Attributes:
    name: Display name.
    normalized_name: Normalized name (for links).
    version: Latest version.
    summary: Its summary.
    status: Project status.
    updated_at: Upload time of the latest release.
  """

  name: str
  normalized_name: str
  version: str | None
  summary: str | None
  status: ProjectStatus
  updated_at: dt.datetime


class ClassifierCount(pydantic.BaseModel):
  """A classifier among the results.

  Attributes:
    classifier: The classifier.
    count: Matching projects that have it.
  """

  classifier: str
  count: int


class SearchResults(pydantic.BaseModel):
  """A page of results.

  Attributes:
    total: Matching projects.
    page: Page number.
    pages: Number of pages.
    hits: Projects on this page.
    classifiers: Classifiers of the matching projects (filter suggestions).
  """

  total: int
  page: int
  pages: int
  hits: list[SearchHit]
  classifiers: list[ClassifierCount]


@router.get('/search')
async def search(
  session: DbSession,
  _viewer: IndexViewer,
  q: Annotated[str, fastapi.Query(max_length=200)] = '',
  c: Annotated[list[str] | None, fastapi.Query(max_length=10)] = None,
  o: Order = Order.RELEVANCE,
  page: Annotated[int, fastapi.Query(ge=1, le=10000)] = 1,
) -> SearchResults:
  """Search local projects by name, summary and keywords, filtered by classifiers.

  Args:
    session: The database session.
    _viewer: Read access check.
    q: Text to find (empty = all projects).
    c: Classifier filters (each must match).
    o: Order.
    page: Page number.

  Returns:
    The results.
  """
  results = await search_service.search(session, q, c or [], o, page)
  return SearchResults(
    total=results.total,
    page=results.page,
    pages=results.pages,
    hits=[
      SearchHit(name=hit.name, normalized_name=hit.normalized_name, version=hit.version, summary=hit.summary, status=hit.status, updated_at=hit.updated_at)
      for hit in results.hits
    ],
    classifiers=[ClassifierCount(classifier=name, count=count) for name, count in results.classifiers],
  )
