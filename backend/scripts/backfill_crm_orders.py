"""按「月」全量覆盖 CRM 订单分析数据（orderAnalyze）。

用途：

- 从 2023-01 起到指定月份，逐月调用内贸/外贸/零售三个订单分析任务；
- 每次同步成功后删除同任务同月份的其它批次，只保留最新一批；
- 可选按期间重建订单全链路宽表，并把旧版本裁剪到指定数量。

用法（backend 目录）：

    python scripts/backfill_crm_orders.py --dry-run
    python scripts/backfill_crm_orders.py --from 2023-01 --to 2026-11
    python scripts/backfill_crm_orders.py --from 2026-11 --to 2026-11 --rebuild-order
    python scripts/backfill_crm_orders.py --from 2023-01 --to 2026-11 --rebuild-order --keep-versions 1

说明：

- `orderAnalyze` 按 ``month`` 返回整月数据，不能一次拉 2023-01 至今；
  本脚本按 46 个月逐月执行，每月内贸/外贸/零售各一次。
- 只有新批次成功后才清理旧批次；失败月份会保留旧数据，便于重试。
- 默认不重建 DWD；加 ``--rebuild-order`` 会逐月构建 ``dwd_order_full_chain``。
- 客户分析、产品线分析、指标重算需在订单宽表重建后另行执行（脚本末尾会提示）。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.base_model import MappedBase  # noqa: E402
from app.core.database import async_db_session, async_engine  # noqa: E402
from app.modules.metadata.model import MetaSyncJobModel, MetaSyncRunModel, SourceObjectModel  # noqa: E402
from app.modules.metadata.sync import execute_meta_sync_job  # noqa: E402
from app.modules.order.build import build_period  # noqa: E402
from app.utils.import_util import ImportUtil  # noqa: E402

ImportUtil.find_models(MappedBase)

ORDER_OBJECTS = {
    "1": "/hs/order/orderAnalyze?type=1",
    "2": "/hs/order/orderAnalyze?type=2",
    "3": "/hs/order/orderAnalyze?type=3",
}


def month_range(start: str, end: str) -> list[str]:
    try:
        start_year, start_month = (int(item) for item in start.split("-", 1))
        end_year, end_month = (int(item) for item in end.split("-", 1))
    except ValueError as exc:
        raise SystemExit("期间格式应为 YYYY-MM") from exc
    if (start_year, start_month) > (end_year, end_month):
        raise SystemExit("--from 不能晚于 --to")
    values: list[str] = []
    year, month = start_year, start_month
    while (year, month) <= (end_year, end_month):
        values.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year += 1
            month = 1
    return values


async def resolve_jobs(types: list[str]) -> dict[str, tuple[int, str]]:
    async with async_db_session() as db:
        result: dict[str, tuple[int, str]] = {}
        for order_type in types:
            object_code = ORDER_OBJECTS[order_type]
            object_id = (
                await db.execute(
                    select(SourceObjectModel.id).where(SourceObjectModel.code == object_code)
                )
            ).scalars().first()
            if object_id is None:
                raise SystemExit(f"来源对象不存在: {object_code}")
            job = (
                await db.execute(
                    select(MetaSyncJobModel).where(
                        MetaSyncJobModel.source_object_id == object_id
                    )
                )
            ).scalars().first()
            if job is None:
                raise SystemExit(f"同步任务不存在: {object_code}")
            result[order_type] = (int(job.id), str(job.name))
        return result


async def run_count(job_id: int, period: str) -> int:
    async with async_db_session() as db:
        return int(
            (
                await db.execute(
                    select(func.count()).select_from(MetaSyncRunModel).where(
                        MetaSyncRunModel.job_id == job_id,
                        MetaSyncRunModel.period_value == period,
                    )
                )
            ).scalar()
            or 0
        )


async def sync_one_month(
    period: str,
    jobs: dict[str, tuple[int, str]],
    retries: int,
) -> tuple[bool, int]:
    """同步一个月；返回 (是否全部成功, 清理旧批次数量)。"""
    deleted_total = 0
    all_ok = True
    for order_type, (job_id, job_name) in jobs.items():
        before = await run_count(job_id, period)
        run_id = None
        for attempt in range(retries + 1):
            run_id = await execute_meta_sync_job(
                job_id,
                period_value=period,
                replace_period=True,
            )
            if run_id is not None:
                break
            if attempt < retries:
                print(f"  {period} type={order_type} 第 {attempt + 1} 次失败，重试", flush=True)
        if run_id is None:
            all_ok = False
            print(f"  {period} type={order_type} 同步失败（{job_name}）", flush=True)
            continue
        after = await run_count(job_id, period)
        deleted = max(before + 1 - after, 0)
        deleted_total += deleted
        print(
            f"  {period} type={order_type} 成功 run={run_id} "
            f"旧批次 {before} -> 当前 {after}（清理 {deleted}）",
            flush=True,
        )
    return all_ok, deleted_total


async def rebuild(period: str, keep_versions: int) -> None:
    async with async_db_session() as db, db.begin():
        result = await build_period(db, period, prune_versions=keep_versions)
    print(
        f"  重建订单宽表 {period} v{result['calc_version']} "
        f"订单 {result['order_count']} 单",
        flush=True,
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description="按月全量覆盖 CRM 订单分析数据")
    parser.add_argument("--from", dest="from_month", default="2023-01", help="起始月份 YYYY-MM")
    parser.add_argument(
        "--to",
        dest="to_month",
        default=datetime.now().strftime("%Y-%m"),
        help="结束月份 YYYY-MM，默认当前月",
    )
    parser.add_argument("--types", default="1,2,3", help="订单类型：1=内贸 2=外贸 3=零售")
    parser.add_argument("--dry-run", action="store_true", help="只打印期间和现有批次数")
    parser.add_argument("--rebuild-order", action="store_true", help="同步后重建订单全链路宽表")
    parser.add_argument("--keep-versions", type=int, default=1, help="订单宽表保留版本数，默认 1")
    parser.add_argument("--retries", type=int, default=1, help="单次同步失败重试次数")
    parser.add_argument("--sleep", type=float, default=0.2, help="每月之间的等待秒数")
    parser.add_argument("--continue-on-error", action="store_true", help="失败后继续下一月")
    args = parser.parse_args()

    types = [item.strip() for item in args.types.split(",") if item.strip()]
    invalid = [item for item in types if item not in ORDER_OBJECTS]
    if invalid:
        raise SystemExit(f"未知订单类型: {invalid}")
    periods = month_range(args.from_month, args.to_month)
    jobs = await resolve_jobs(types)

    print(f"期间 {periods[0]} ~ {periods[-1]}，共 {len(periods)} 个月，类型 {types}")
    if args.dry_run:
        for period in periods:
            counts = []
            for order_type, (job_id, _name) in jobs.items():
                counts.append(f"type{order_type}={await run_count(job_id, period)}")
            print(f"  {period}: " + ", ".join(counts))
        print("dry-run 完成，未调用接口、未删除数据")
        await async_engine.dispose()
        return

    failed: list[str] = []
    deleted_total = 0
    for index, period in enumerate(periods, start=1):
        print(f"[{index}/{len(periods)}] {period}", flush=True)
        ok, deleted = await sync_one_month(period, jobs, max(args.retries, 0))
        deleted_total += deleted
        if ok and args.rebuild_order:
            try:
                await rebuild(period, max(args.keep_versions, 1))
            except Exception as exc:  # noqa: BLE001
                ok = False
                print(f"  重建订单宽表失败: {type(exc).__name__}: {exc}", flush=True)
        if not ok:
            failed.append(period)
            if not args.continue_on_error:
                print("遇到失败，停止；可加 --continue-on-error 跳过失败月份", flush=True)
                break
        if index < len(periods) and args.sleep > 0:
            await asyncio.sleep(args.sleep)

    print(
        f"完成：月份 {len(periods) - len(failed)}/{len(periods)}，"
        f"清理旧批次 {deleted_total} 条，失败月份 {failed or '无'}"
    )
    if args.rebuild_order:
        print("下一步：逐期重建客户/产品分析并重算受影响指标")
    else:
        print("下一步：python scripts/run_order_build.py --all（重建订单宽表）")
    await async_engine.dispose()
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
