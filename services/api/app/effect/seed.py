"""效果工程初始化：灰度开关默认值 + 相似案例种子导入。

用法：
    python -m app.effect.seed
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.db.session import dispose_engine, session_scope
from app.effect import cases as case_service
from app.effect import flags as flag_service


async def seed_effect() -> dict[str, Any]:
    async with session_scope() as db:
        flag_rows = await flag_service.list_flags(db)
        case_rows = await case_service.list_cases(db, limit=1)
        if not case_rows:
            seeded = await case_service.seed_similar_cases(db)
        else:
            seeded = {"total": len(case_rows), "seeded": 0}
    return {
        "flags": len(flag_rows),
        "flag_keys": [row.key for row in flag_rows],
        "similar_cases": seeded,
    }


async def _main() -> None:
    try:
        result = await seed_effect()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(_main())
