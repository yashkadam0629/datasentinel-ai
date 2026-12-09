"""Before/after DataFrame comparison used by the Validation Agent (pandas only)."""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd


def compare_frames(before: pd.DataFrame, after: pd.DataFrame, key: Optional[str] = None) -> dict[str, Any]:
    """Compare original vs corrected output: rows, columns, key coverage, changed values."""
    res: dict[str, Any] = {
        "rows_before": len(before), "rows_after": len(after), "row_delta": len(after) - len(before),
        "columns_removed": sorted(set(before.columns) - set(after.columns)),
        "columns_added": sorted(set(after.columns) - set(before.columns)),
    }
    if key and key in before.columns and key in after.columns:
        kb = set(before[key].dropna().astype(str))
        ka = set(after[key].dropna().astype(str))
        res.update(keys_only_in_before=len(kb - ka), keys_only_in_after=len(ka - kb),
                   duplicate_keys_before=int(before[key].dropna().duplicated().sum()),
                   duplicate_keys_after=int(after[key].dropna().duplicated().sum()))
        common = [c for c in before.columns if c in after.columns and c != key]
        b = before.dropna(subset=[key]).drop_duplicates(key).assign(**{key: lambda d: d[key].astype(str)}).set_index(key)
        a = after.dropna(subset=[key]).drop_duplicates(key).assign(**{key: lambda d: d[key].astype(str)}).set_index(key)
        idx = b.index.intersection(a.index)
        if len(idx) and common:
            bb, aa = b.loc[idx, common], a.loc[idx, common]
            res["changed_cells_in_common_rows"] = int((bb.ne(aa) & ~(bb.isna() & aa.isna())).sum().sum())
        else:
            res["changed_cells_in_common_rows"] = 0
    return res
