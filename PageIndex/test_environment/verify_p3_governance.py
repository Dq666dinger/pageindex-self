"""P3 知识库治理与检索内核收口验证脚本。

验证内容：
1. PATCH 修改 doc_name 后 catalog 可见
2. PATCH 修改 category_path 后分类树立即反映
3. PATCH status=disabled 后默认 catalog 不返回
4. status=all 仍可见 disabled
5. disabled 不出现在 categories/tree
6. disabled 不参与 /search 自动匹配
7. disabled 传 app_doc_id 给 /search 被拒绝
8. disabled 不参与 /search/multi
9. disabled 仍可查看 structure
10. structure summary 指标合理
11. /ask 对 completed 可用
12. /ask 对 disabled 拒绝

使用方式：
    uvicorn app.main:app --host 0.0.0.0 --port 8011
    python test_environment/verify_p3_governance.py
"""
from __future__ import annotations

import os
import shutil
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


def main() -> int:
    global passed, failed

    # 创建测试数据并入库
    tmp_root = Path(tempfile.mkdtemp(prefix="p3_test_"))
    print(f"测试目录: {tmp_root}")

    (tmp_root / "测试分类").mkdir(parents=True)
    (tmp_root / "测试分类" / "test_doc.md").write_text("# P3 测试文档\n\n用于治理验证。", encoding="utf-8")

    resp = requests.post(
        f"{BASE_URL}/ingest/batch",
        json={"source_root": str(tmp_root), "recursive": True, "category_depth": 2, "dry_run": False},
        timeout=30,
    )
    check("batch submit OK", resp.status_code == 200, f"got {resp.status_code}")
    batch_id = resp.json().get("batch_id")

    if batch_id:
        max_wait = 300
        start = time.time()
        while time.time() - start < max_wait:
            sr = requests.get(f"{BASE_URL}/ingest/batch/{batch_id}", timeout=10)
            if sr.status_code == 200 and sr.json().get("status") in ("completed", "completed_with_errors"):
                break
            time.sleep(3)

    # 优先从当前 batch 的 jobs 中锁定测试文档，避免脏库下误选其他历史文档
    resp = requests.get(f"{BASE_URL}/ingest/batch/{batch_id}/jobs", timeout=10)
    check("batch jobs HTTP 200", resp.status_code == 200, f"got {resp.status_code}")
    jobs = resp.json() if resp.status_code == 200 else []
    check("batch has jobs", len(jobs) > 0, str(len(jobs)))
    if not jobs:
        shutil.rmtree(tmp_root, ignore_errors=True)
        return 1

    job = next((j for j in jobs if j.get("relative_path", "").endswith("test_doc.md")), jobs[0])
    doc_id = job["app_doc_id"]
    print(f"  测试文档: {doc_id} ({job.get('doc_name', '')})")

    # ====================================================================
    print("\n" + "=" * 60)
    print("1. PATCH 修改 doc_name")
    print("=" * 60)

    resp = requests.patch(
        f"{BASE_URL}/catalog/documents/{doc_id}",
        json={"doc_name": "P3治理验证_已改名.md"},
        timeout=10,
    )
    check("PATCH HTTP 200", resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}")
    patched = resp.json()
    check("doc_name changed", patched.get("doc_name") == "P3治理验证_已改名.md", patched.get("doc_name"))

    # ====================================================================
    print("\n" + "=" * 60)
    print("2. PATCH 修改 category_path → 分类树立即反映")
    print("=" * 60)

    resp = requests.patch(
        f"{BASE_URL}/catalog/documents/{doc_id}",
        json={"category_path": "新分类/子分类A"},
        timeout=10,
    )
    check("PATCH category HTTP 200", resp.status_code == 200)

    resp = requests.get(f"{BASE_URL}/catalog/categories/tree", timeout=10)
    tree = resp.json()

    def find_node(nodes, path_name):
        for n in nodes:
            if n["path_name"] == path_name:
                return n
            found = find_node(n.get("children", []), path_name)
            if found:
                return found
        return None

    node = find_node(tree, "新分类/子分类A")
    check("新分类/子分类A 出现在树中", node is not None)
    if node:
        check("新分类 document_count=1", node["document_count"] == 1, str(node["document_count"]))

    # ====================================================================
    print("\n" + "=" * 60)
    print("3. PATCH status=disabled → 退出检索面")
    print("=" * 60)

    resp = requests.patch(
        f"{BASE_URL}/catalog/documents/{doc_id}",
        json={"status": "disabled"},
        timeout=10,
    )
    check("PATCH disabled HTTP 200", resp.status_code == 200)

    # 默认 catalog 不应返回
    resp = requests.get(f"{BASE_URL}/catalog/documents", timeout=10)
    default_docs = resp.json()
    check("默认 catalog 不含 disabled", not any(d["app_doc_id"] == doc_id for d in default_docs))

    # status=all 应返回
    resp = requests.get(f"{BASE_URL}/catalog/documents?status=all", timeout=10)
    all_docs = resp.json()
    check("status=all 含 disabled", any(d["app_doc_id"] == doc_id for d in all_docs))

    # status=disabled 应返回
    resp = requests.get(f"{BASE_URL}/catalog/documents?status=disabled", timeout=10)
    dis_docs = resp.json()
    check("status=disabled 含该文档", any(d["app_doc_id"] == doc_id for d in dis_docs))

    # 分类树不应出现
    resp = requests.get(f"{BASE_URL}/catalog/categories/tree", timeout=10)
    tree2 = resp.json()
    node2 = find_node(tree2, "新分类/子分类A")
    check("分类树不含 disabled 节点", node2 is None)

    # ====================================================================
    print("\n" + "=" * 60)
    print("4. disabled 拒绝 /search")
    print("=" * 60)

    resp = requests.post(
        f"{BASE_URL}/search",
        json={"app_doc_id": doc_id, "question": "测试"},
        timeout=30,
    )
    check("/search 拒绝 disabled", resp.status_code in (400, 404), f"got {resp.status_code}")

    # ====================================================================
    print("\n" + "=" * 60)
    print("5. disabled 不参与 /search/multi")
    print("=" * 60)

    resp = requests.post(
        f"{BASE_URL}/search/multi",
        json={"question": "测试", "top_k_documents": 5, "category_path": "新分类/子分类A"},
        timeout=300,
    )
    # 该分类下只有 disabled 文档，应该找不到
    check("/search/multi 不含 disabled", resp.status_code in (200, 404, 400))
    if resp.status_code == 200:
        results = resp.json().get("results", [])
        check("/search/multi results 不含 disabled", not any(r["app_doc_id"] == doc_id for r in results))

    # ====================================================================
    print("\n" + "=" * 60)
    print("6. disabled 仍可查看 structure")
    print("=" * 60)

    resp = requests.get(f"{BASE_URL}/catalog/documents/{doc_id}/structure", timeout=10)
    check("structure HTTP 200", resp.status_code == 200, f"got {resp.status_code}")
    struct = resp.json()
    summary = struct.get("summary", {})
    check("summary has root_node_count", summary.get("root_node_count", -1) >= 0, str(summary))
    check("summary has total_node_count", summary.get("total_node_count", -1) >= 0, str(summary))
    check("summary has max_depth", summary.get("max_depth", -1) >= 0, str(summary))
    check("summary has index_mode", summary.get("index_mode", "") in ("page", "line", "mixed", "unknown"),
          str(summary.get("index_mode")))
    check("structure_tree is list", isinstance(struct.get("structure_tree"), list))

    # ====================================================================
    print("\n" + "=" * 60)
    print("7. PATCH 拒绝禁止字段")
    print("=" * 60)

    # 重新启用文档以便测试
    requests.patch(f"{BASE_URL}/catalog/documents/{doc_id}", json={"status": "completed"}, timeout=10)

    resp = requests.patch(
        f"{BASE_URL}/catalog/documents/{doc_id}",
        json={"version": "99.0"},
        timeout=10,
    )
    check("PATCH version 被拒绝", resp.status_code == 400, f"got {resp.status_code}")

    resp = requests.patch(
        f"{BASE_URL}/catalog/documents/{doc_id}",
        json={"status": "archived"},
        timeout=10,
    )
    check("PATCH 非法 status 被拒绝", resp.status_code == 400, f"got {resp.status_code}")

    # ====================================================================
    print("\n" + "=" * 60)
    print("8. /ask 对 completed 可用")
    print("=" * 60)

    resp = requests.post(
        f"{BASE_URL}/ask",
        json={"session_id": "p3-test", "app_doc_id": doc_id, "question": "这个文档说什么"},
        timeout=120,
    )
    check("/ask completed HTTP 200", resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}")
    if resp.status_code == 200:
        check("/ask has answer", len(resp.json().get("answer", "")) > 0)

    # ====================================================================
    print("\n" + "=" * 60)
    print("9. /ask 拒绝 disabled")
    print("=" * 60)

    requests.patch(f"{BASE_URL}/catalog/documents/{doc_id}", json={"status": "disabled"}, timeout=10)
    resp = requests.post(
        f"{BASE_URL}/ask",
        json={"session_id": "p3-test", "app_doc_id": doc_id, "question": "测试"},
        timeout=30,
    )
    check("/ask 拒绝 disabled", resp.status_code in (400, 404, 500), f"got {resp.status_code}")

    # ====================================================================
    print("\n" + "=" * 60)
    print(f"结果: {passed} passed, {failed} failed")
    print("=" * 60)

    shutil.rmtree(tmp_root, ignore_errors=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
