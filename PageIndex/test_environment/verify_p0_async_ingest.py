"""P0 异步入库验证脚本。

验证内容：
1. POST /ingest/async 能快速返回 job
2. GET /ingest/jobs/{job_id} 能查询状态
3. 异步任务最终 completed
4. /catalog/documents 能查到文档
5. /search 能检索该文档

使用方式：
    # 先启动服务
    cd /home/lenovo/pageindex-service-v0.5
    source venv/bin/activate
    uvicorn app.main:app --host 0.0.0.0 --port 8011

    # 运行验证
    python test_environment/verify_p0_async_ingest.py

环境变量：
    BASE_URL: API 地址（默认 http://127.0.0.1:8011）
    SOURCE_PATH: 测试文档路径
"""
from __future__ import annotations

import json
import os
import sys
import time

import requests

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8011")
SOURCE_PATH = os.getenv(
    "SOURCE_PATH",
    "/mnt/c/Users/lenovo/Desktop/三创赛项目/SocialPulse_答辩完全指南_1b997ebb.docx",
)

# 默认使用强结构样本（如果 SOURCE_PATH 不存在）
STRUCTURED_SAMPLE = os.getenv("STRUCTURED_SAMPLE", "")

SESSION = requests.Session()
SESSION.trust_env = False


def wait_for_job(job_id: str, max_wait: int = 120) -> dict:
    """轮询等待 job 完成。"""
    url = f"{BASE_URL}/ingest/jobs/{job_id}"
    started = time.perf_counter()

    while True:
        elapsed = time.perf_counter() - started
        if elapsed > max_wait:
            raise TimeoutError(f"Job {job_id} did not complete in {max_wait}s")

        resp = SESSION.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()

        status = data.get("status", "")
        print(f"  [{elapsed:.1f}s] status={status}, progress={data.get('progress_message', '')}")

        if status == "completed":
            return data
        elif status == "failed":
            raise RuntimeError(f"Job failed: {data.get('error_type')}: {data.get('error_message')}")

        time.sleep(2)


def main() -> int:
    print(f"BASE_URL: {BASE_URL}")
    print(f"SOURCE_PATH: {SOURCE_PATH}")

    # 检查服务是否运行
    try:
        resp = SESSION.get(f"{BASE_URL}/health", timeout=5)
        resp.raise_for_status()
        print(f"Health check: {resp.json()}")
    except Exception as e:
        print(f"ERROR: Service not running: {e}")
        return 1

    # Step 1: 提交异步任务
    print("\n=== Step 1: Submit async ingest ===")
    payload = {
        "source_path": SOURCE_PATH,
        "source_department": "test",
        "tags": ["p0", "async", "verify"],
    }
    resp = SESSION.post(f"{BASE_URL}/ingest/async", json=payload, timeout=10)
    resp.raise_for_status()
    job_data = resp.json()
    print(f"Job created: {json.dumps(job_data, ensure_ascii=False)}")

    job_id = job_data["job_id"]
    app_doc_id = job_data["app_doc_id"]

    # Step 2: 等待完成
    print("\n=== Step 2: Wait for completion ===")
    try:
        result = wait_for_job(job_id, max_wait=180)
        print(f"Job completed: latency_ms={result.get('latency_ms', 0)}")
    except (TimeoutError, RuntimeError) as e:
        print(f"ERROR: {e}")
        return 1

    # Step 3: 查询 catalog
    print("\n=== Step 3: Check catalog ===")
    resp = SESSION.get(f"{BASE_URL}/catalog/documents/{app_doc_id}", timeout=10)
    if resp.status_code == 200:
        doc_data = resp.json()
        print(f"Document in catalog: {doc_data.get('doc_name', '')}")
    else:
        print(f"WARNING: Document not in catalog: {resp.status_code}")
        return 1

    # Step 4: 搜索验证
    print("\n=== Step 4: Search verification ===")
    search_payload = {
        "app_doc_id": app_doc_id,
        "question": "这个项目的核心技术是什么？",
    }
    resp = SESSION.post(f"{BASE_URL}/search", json=search_payload, timeout=120)
    resp.raise_for_status()
    search_data = resp.json()
    print(f"Search result: pages={search_data.get('pages', '')}, latency_ms={search_data.get('latency_ms', 0)}")
    print(f"Content length: {len(search_data.get('content', ''))}")

    if not search_data.get("content"):
        print("ERROR: Search returned empty content")
        return 1

    print("\n=== PASSED ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
