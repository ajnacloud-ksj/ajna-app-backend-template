"""Data-client failures as the SDK 7 client raises them (ajna-cloud-sdk #725).

The real data client never RETURNS ``{"success": False}``: a refused or failed data call raises
one of the ``ajna_cloud.data_errors`` kinds. A fake that returns the failure dict tests a client
that no longer exists, so a test fake raises :func:`data_error` instead.
"""
from ajna_cloud.data_errors import (
    DataAccessDenied,
    DataCallFailed,
    DataConflict,
    DataRejected,
    DataTableMissing,
    DataUnavailable,
)

#: The status the data service answers with for each kind.
_STATUS = {
    DataAccessDenied: 403,
    DataTableMissing: 400,
    DataConflict: 409,
    DataRejected: 400,
    DataUnavailable: 503,
}
_DEFAULT_CODE = {DataTableMissing: "TABLE_NOT_FOUND"}


def data_error(kind: type[DataCallFailed], operation: str = "QUERY", table: str = "",
               code: str = "") -> DataCallFailed:
    """The error the real client raises for a failed ``operation`` on ``table``."""
    return kind(status=_STATUS[kind], code=code or _DEFAULT_CODE.get(kind, ""),
                operation=operation, table=table or None)
