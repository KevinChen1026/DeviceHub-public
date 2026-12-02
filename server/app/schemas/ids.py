"""Row ids as route parameters.

SQLite stores integers in 64 bits. A larger value in a path or a query string
makes the driver raise OverflowError when the id is bound to a statement, which
was a 500; with these types it is a 422 before any route code runs. Ids start at
1 (AUTOINCREMENT), so 0 and negative numbers are refused as well.
"""

from typing import Annotated

from fastapi import Path, Query

INT64_MAX = 2**63 - 1

# A path parameter such as {device_id}.
RowId = Annotated[int, Path(ge=1, le=INT64_MAX)]
# An optional filter such as ?device_id=.
RowIdFilter = Annotated[int | None, Query(ge=1, le=INT64_MAX)]
