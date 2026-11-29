"""What people do with documents: the review actions, their rules and page previews.

- `review.actions`: approve (optionally with corrected data), validate corrected data,
  reject, retry (FAILED, or an admin's retry of a stuck document), reclassify, and
  `available_actions` (GraphQL `availableActions`);
- `review.findings`: rule results for corrected data and findings / field states in the
  API's shape (one serializer for REST and GraphQL);
- `review.data`: the corrected invoice a person sends, and what it changed;
- `review.errors`: why an action was refused, as the API's error codes;
- `review.previews`: page previews (PNG), rendered in a killable child process, cached.

Used by the REST endpoints (`api/rest/document_actions.py`, `api/rest/document_files.py`)
and by GraphQL. Kept free of imports at package level: `review.previews` is imported by
the renderer's child process.
"""
