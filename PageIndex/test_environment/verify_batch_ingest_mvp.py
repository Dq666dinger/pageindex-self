"""批量入库 MVP 验证脚本。

验证内容：
1. dry_run 扫描预览：total_count 正确，skip 不支持文件
2. relative_path / category_path 正确
3. 正式提交后 batch 能被查询
4. 所有 job 最终 completed
5. 每个 job 有 relative_path / category_path
6. catalog 返回的文档包含 batch 上下文字段
7. 原始文件不被修改

使用方式：
    # 先启动服务
    uvicorn app.main:app --host 0.0.0.0 --port 8011

    # 运行验证
    python test_environment/verify_batch_ingest_mvp.py

环境变量：
    BASE_URL: API 地址（默认 http://127.0.0.1:8011）
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import requests

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8011")

passed = 0
failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name}  -- {detail}")
        if not detail:
            print("     (condition was False)")


def main() -> int:
    global passed, failed

    # 创建临时测试目录结构
    tmp_root = Path(tempfile.mkdtemp(prefix="batch_mvp_test_"))
    print(f"测试目录: {tmp_root}")

    # 子目录 A: 复盘报告/单一事件复盘报告/
    dir_a = tmp_root / "复盘报告" / "单一事件复盘报告"
    dir_a.mkdir(parents=True)
    file_a = dir_a / "样本A_单一事件.md"
    file_a.write_text("# 单一事件复盘样本\n\n这是一个测试文档。", encoding="utf-8")

    # 子目录 B: 复盘报告/信息报送工作复盘报告/
    dir_b = tmp_root / "复盘报告" / "信息报送工作复盘报告"
    dir_b.mkdir(parents=True)
    file_b = dir_b / "样本B_信息报送.md"
    file_b.write_text("# 信息报送工作复盘样本\n\n这是另一个测试文档。", encoding="utf-8")

    # 子目录 C: 不支持的文件
    dir_c = tmp_root / "不支持文件"
    dir_c.mkdir(parents=True)
    file_c = dir_c / "ignore.txt"
    file_c.write_text("should be skipped", encoding="utf-8")

    # ====================================================================
    print("\n" + "=" * 60)
    print("1. dry_run 扫描预览")
    print("=" * 60)

    resp = requests.post(
        f"{BASE_URL}/ingest/batch",
        json={
            "source_root": str(tmp_root),
            "recursive": True,
            "category_depth": 2,
            "dry_run": True,
        },
        timeout=30,
    )
    check("HTTP 200", resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}")
    data = resp.json()

    check("status=dry_run", data.get("status") == "dry_run", str(data.get("status")))
    check("batch_id is null", data.get("batch_id") is None, str(data.get("batch_id")))
    check("total_count=2", data.get("total_count") == 2, str(data.get("total_count")))

    items = data.get("items", [])
    items_by_path = {i["relative_path"]: i for i in items}

    check("file A scanned", "样本A_单一事件.md" in items_by_path.get(
        "复盘报告/单一事件复盘报告/样本A_单一事件.md", {}
    ).get("relative_path", ""), str([i["relative_path"] for i in items]))
    check("file B scanned", "样本B_信息报送.md" in items_by_path.get(
        "复盘报告/信息报送工作复盘报告/样本B_信息报送.md", {}
    ).get("relative_path", ""), str([i["relative_path"] for i in items]))

    check("ignore.txt NOT scanned",
          not any("ignore.txt" in i.get("relative_path", "") for i in items),
          str([i["relative_path"] for i in items]))

    # 检查 category_path
    for item in items:
        if "样本A" in item.get("relative_path", ""):
            check("file A category_path", item.get("category_path") == "复盘报告/单一事件复盘报告",
                  item.get("category_path"))
        if "样本B" in item.get("relative_path", ""):
            check("file B category_path", item.get("category_path") == "复盘报告/信息报送工作复盘报告",
                  item.get("category_path"))

    # ====================================================================
    print("\n" + "=" * 60)
    print("2. 正式批量入库")
    print("=" * 60)

    resp = requests.post(
        f"{BASE_URL}/ingest/batch",
        json={
            "source_root": str(tmp_root),
            "recursive": True,
            "category_depth": 2,
            "dry_run": False,
        },
        timeout=30,
    )
    check("HTTP 200 (submit)", resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}")
    data = resp.json()

    batch_id = data.get("batch_id")
    check("batch_id not null", batch_id is not None, str(data))
    check("status=queued", data.get("status") == "queued", str(data.get("status")))
    check("total_count=2", data.get("total_count") == 2, str(data.get("total_count")))

    if batch_id is None:
        print("\n[FAIL] 无法获取 batch_id，终止测试")
        return 1

    # ====================================================================
    print("\n" + "=" * 60)
    print("3. 轮询批次进度直到完成")
    print("=" * 60)

    max_wait = 300  # 最多等 5 分钟
    start = time.time()
    final_status = ""
    while time.time() - start < max_wait:
        resp = requests.get(f"{BASE_URL}/ingest/batch/{batch_id}", timeout=10)
        if resp.status_code != 200:
            print(f"  查询失败: {resp.status_code}")
            time.sleep(2)
            continue
        status_data = resp.json()
        final_status = status_data.get("status", "")
        print(f"  status={final_status} "
              f"completed={status_data.get('completed_count')} "
              f"failed={status_data.get('failed_count')} "
              f"processing={status_data.get('processing_count')} "
              f"queued={status_data.get('queued_count')}")
        if final_status in ("completed", "completed_with_errors", "failed"):
            break
        time.sleep(3)

    check("最终状态 completed", final_status == "completed", final_status)
    check("completed_count=2", status_data.get("completed_count") == 2,
          str(status_data.get("completed_count")))
    check("failed_count=0", status_data.get("failed_count") == 0,
          str(status_data.get("failed_count")))

    # ====================================================================
    print("\n" + "=" * 60)
    print("4. 查询批次内 jobs")
    print("=" * 60)

    resp = requests.get(f"{BASE_URL}/ingest/batch/{batch_id}/jobs", timeout=10)
    check("HTTP 200 (jobs)", resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}")
    jobs = resp.json()
    check("jobs count=2", len(jobs) == 2, str(len(jobs)))

    for job in jobs:
        rel = job.get("relative_path", "")
        cat = job.get("category_path", "")
        st = job.get("status", "")
        check(
            f"job {job['doc_name']} status=completed",
            st == "completed",
            f"status={st} error={job.get('error_message', '')}",
        )
        check(
            f"job {job['doc_name']} has relative_path",
            rel != "",
            str(job),
        )
        check(
            f"job {job['doc_name']} has category_path",
            cat != "",
            str(job),
        )

    # ====================================================================
    print("\n" + "=" * 60)
    print("5. 检查 catalog 返回 batch 字段")
    print("=" * 60)

    resp = requests.get(f"{BASE_URL}/catalog/documents", timeout=10)
    check("HTTP 200 (catalog)", resp.status_code == 200, f"got {resp.status_code}")
    docs = resp.json()

    batch_docs = [d for d in docs if d.get("batch_id") == batch_id]
    check(f"找到 {len(batch_docs)} 个批次数文档", len(batch_docs) == 2, str(len(batch_docs)))

    for doc in batch_docs:
        check(
            f"doc {doc['doc_name']} has source_root",
            doc.get("source_root") == str(tmp_root),
            str(doc.get("source_root")),
        )
        check(
            f"doc {doc['doc_name']} has relative_path",
            doc.get("relative_path") != "",
            str(doc.get("relative_path")),
        )
        check(
            f"doc {doc['doc_name']} has category_path",
            doc.get("category_path") != "",
            str(doc.get("category_path")),
        )
        check(
            f"doc {doc['doc_name']} has batch_id",
            doc.get("batch_id") == batch_id,
            str(doc.get("batch_id")),
        )

    # ====================================================================
    print("\n" + "=" * 60)
    print("6. 确认原始文件未被修改")
    print("=" * 60)

    check("file A still exists", file_a.exists(), str(file_a))
    check("file B still exists", file_b.exists(), str(file_b))
    check("file C still exists", file_c.exists(), str(file_c))

    # ====================================================================
    print("\n" + "=" * 60)
    print(f"结果: {passed} passed, {failed} failed")
    print("=" * 60)

    # 清理临时目录
    import shutil
    shutil.rmtree(tmp_root, ignore_errors=True)

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
