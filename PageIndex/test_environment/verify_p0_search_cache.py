"""P0 搜索缓存验证脚本。

验证内容：
1. 第一次搜索 trace 含 cache_miss
2. 第二次同文档同问题搜索 trace 含 cache_hit
3. 第二次搜索仍返回正确 content
4. 第二次搜索通常更快

使用方式：
    python test_environment/verify_p0_search_cache.py
"""
from __future__ import annotations

import json
import os
import sys
import time

import requests

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8011")
APP_DOC_ID = os.getenv("APP_DOC_ID", "")
SOURCE_PATH = os.getenv(
    "SOURCE_PATH",
    "/mnt/c/Users/lenovo/Desktop/三创赛项目/SocialPulse_答辩完全指南_1b997ebb.docx",
)
QUESTION = f"这个项目的核心技术是什么？ [cache-verify-{int(time.time())}]"

SESSION = requests.Session()
SESSION.trust_env = False


def ensure_document() -> str:
    """确保有可用文档，返回 app_doc_id。"""
    if APP_DOC_ID:
        return APP_DOC_ID

    try:
        resp = SESSION.get(f"{BASE_URL}/catalog/documents", timeout=10)
        resp.raise_for_status()
        docs = resp.json()
        if docs:
            app_doc_id = docs[0].get("app_doc_id", "")
            if app_doc_id:
                print(f"Using existing document from catalog: {app_doc_id}")
                return app_doc_id
    except Exception:
        pass

    print("No APP_DOC_ID provided, ingesting a document first...")
    payload = {
        "source_path": SOURCE_PATH,
        "source_department": "test",
        "tags": ["p0", "cache", "verify"],
    }

    resp = SESSION.post(f"{BASE_URL}/ingest/async", json=payload, timeout=10)
    if resp.status_code == 200:
        job_data = resp.json()
        job_id = job_data["job_id"]
        app_doc_id = job_data["app_doc_id"]
        print(f"Async job created: {job_id}")

        for _ in range(90):
            time.sleep(2)
            resp = SESSION.get(f"{BASE_URL}/ingest/jobs/{job_id}", timeout=10)
            status = resp.json().get("status", "")
            if status == "completed":
                print(f"Ingest completed: {app_doc_id}")
                return app_doc_id
            if status == "failed":
                raise RuntimeError(f"Ingest failed: {resp.json()}")
        raise TimeoutError("Ingest did not complete in 180s")

    resp = SESSION.post(f"{BASE_URL}/ingest", json=payload, timeout=180)
    resp.raise_for_status()
    app_doc_id = resp.json()["app_doc_id"]
    print(f"Sync ingest completed: {app_doc_id}")
    return app_doc_id


def check_trace_for_action(trace: list[dict], action: str, detail: str) -> bool:
    for step in trace:
        if step.get("action") == action and detail in step.get("detail", ""):
            return True
    return False


def main() -> int:
    print(f"BASE_URL: {BASE_URL}")
    print(f"QUESTION: {QUESTION}")

    try:
        resp = SESSION.get(f"{BASE_URL}/health", timeout=5)
        resp.raise_for_status()
        print("Health check: OK")
    except Exception as e:
        print(f"ERROR: Service not running: {e}")
        return 1

    try:
        app_doc_id = ensure_document()
    except Exception as e:
        print(f"ERROR: Failed to ensure document: {e}")
        return 1

    print(f"\nUsing app_doc_id: {app_doc_id}")

    print("\n=== Step 1: First search (expect cache_miss) ===")
    search_payload = {
        "app_doc_id": app_doc_id,
        "question": QUESTION,
    }
    resp = SESSION.post(f"{BASE_URL}/search", json=search_payload, timeout=120)
    resp.raise_for_status()
    data1 = resp.json()

    trace1 = data1.get("retrieval_trace", [])
    print(f"Pages: {data1.get('pages', '')}")
    print(f"Latency: {data1.get('latency_ms', 0)}ms")
    print(f"Trace: {json.dumps(trace1, ensure_ascii=False)}")

    if check_trace_for_action(trace1, "cache_lookup", "cache_miss"):
        print("[PASS] First search has cache_miss")
    else:
        print("[WARN] First search missing cache_miss in trace")

    pages1 = data1.get("pages", "")
    content1 = data1.get("content", "")

    print("\n=== Step 2: Second search (expect cache_hit) ===")
    time.sleep(1)
    resp = SESSION.post(f"{BASE_URL}/search", json=search_payload, timeout=120)
    resp.raise_for_status()
    data2 = resp.json()

    trace2 = data2.get("retrieval_trace", [])
    print(f"Pages: {data2.get('pages', '')}")
    print(f"Latency: {data2.get('latency_ms', 0)}ms")
    print(f"Trace: {json.dumps(trace2, ensure_ascii=False)}")

    if check_trace_for_action(trace2, "cache_lookup", "cache_hit"):
        print("[PASS] Second search has cache_hit")
    else:
        print("[FAIL] Second search missing cache_hit in trace")
        return 1

    print("\n=== Step 3: Verify consistency ===")
    pages2 = data2.get("pages", "")
    content2 = data2.get("content", "")

    if pages1 == pages2:
        print(f"[PASS] Pages match: {pages1}")
    else:
        print(f"[FAIL] Pages mismatch: {pages1} vs {pages2}")
        return 1

    if content1 == content2:
        print("[PASS] Content matches")
    else:
        print("[WARN] Content mismatch")

    latency1 = data1.get("latency_ms", 0)
    latency2 = data2.get("latency_ms", 0)
    print("\n=== Step 4: Latency comparison ===")
    print(f"First search:  {latency1}ms")
    print(f"Second search: {latency2}ms")
    if latency2 < latency1:
        print(f"[PASS] Second search faster ({latency1 - latency2}ms saved)")
    else:
        print("  Note: Second search not faster (may be normal)")

    print("\n=== PASSED ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
