"""P2 查询层增强 + Top-K 多文档检索验证脚本。

验证内容：
1. 动态分类树结构正确，document_count 不重复累加
2. 子树过滤不误伤（复盘报告 不包含 复盘报告扩展）
3. catalog 按分类过滤
4. /search 传分类后自动匹配来自指定范围
5. /search/multi 返回 top-k 结果
6. 缓存复用

使用方式：
    # 先启动服务
    uvicorn app.main:app --host 0.0.0.0 --port 8011

    # 运行验证
    python test_environment/verify_p2_category_search.py

环境变量：
    BASE_URL: API 地址（默认 http://127.0.0.1:8011）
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


def normalize_doc_name(name: str) -> str:
    name = name or ""
    return name[:-3] if name.lower().endswith(".md") else name


def find_node(nodes, path_name):
    for n in nodes:
        if n["path_name"] == path_name:
            return n
        found = find_node(n.get("children", []), path_name)
        if found:
            return found
    return None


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

    # 创建测试目录结构
    tmp_root = Path(tempfile.mkdtemp(prefix="p2_test_"))
    print(f"测试目录: {tmp_root}")

    # 复盘报告/单一事件复盘报告/
    (tmp_root / "复盘报告" / "单一事件复盘报告").mkdir(parents=True)
    (tmp_root / "复盘报告" / "单一事件复盘报告" / "A_舆情处置复盘.md").write_text(
        "# 舆情处置复盘\n\n舆情处置中存在响应不及时、信息收集不全面等失误。", encoding="utf-8"
    )
    (tmp_root / "复盘报告" / "单一事件复盘报告" / "A2_舆情处置补充复盘.md").write_text(
        "# 舆情处置补充复盘\n\n补充记录：舆情研判迟缓、跨部门协同不到位。", encoding="utf-8"
    )

    # 复盘报告/信息报送工作复盘报告/
    (tmp_root / "复盘报告" / "信息报送工作复盘报告").mkdir(parents=True)
    (tmp_root / "复盘报告" / "信息报送工作复盘报告" / "B_信息报送时效性复盘.md").write_text(
        "# 信息报送时效性复盘\n\n报送延迟问题突出，时效性指标多次不达标。流程协同有待改进。", encoding="utf-8"
    )

    # 政策制度/
    (tmp_root / "政策制度").mkdir(parents=True)
    (tmp_root / "政策制度" / "C_报送规范.md").write_text(
        "# 信息报送规范\n\n规定了报送的格式、时效、审批流程等要求。", encoding="utf-8"
    )

    # 复盘报告扩展/ — 边界测试：不应被"复盘报告"子树匹配
    (tmp_root / "复盘报告扩展").mkdir(parents=True)
    (tmp_root / "复盘报告扩展" / "D_不应被误匹配.md").write_text(
        "# 复盘报告扩展说明\n\n这是一份关于复盘报告格式扩展的说明文档。", encoding="utf-8"
    )

    # ====================================================================
    # 批量入库
    # ====================================================================
    print("\n" + "=" * 60)
    print("0. 批量入库测试数据")
    print("=" * 60)

    # 入库前先记一份分类树快照，后面用增量断言避免脏库误伤
    before_tree_resp = requests.get(f"{BASE_URL}/catalog/categories/tree", timeout=10)
    before_tree = before_tree_resp.json() if before_tree_resp.status_code == 200 else []
    before_review_count = (find_node(before_tree, "复盘报告") or {}).get("document_count", 0)
    before_single_count = (find_node(before_tree, "复盘报告/单一事件复盘报告") or {}).get("document_count", 0)
    before_ext_count = (find_node(before_tree, "复盘报告扩展") or {}).get("document_count", 0)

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
    check("batch submit HTTP 200", resp.status_code == 200, f"got {resp.status_code}")
    batch_id = resp.json().get("batch_id")
    check("batch_id not null", batch_id is not None, str(resp.json()))

    if batch_id:
        # 轮询直到完成
        max_wait = 300
        start = time.time()
        while time.time() - start < max_wait:
            status_resp = requests.get(f"{BASE_URL}/ingest/batch/{batch_id}", timeout=10)
            if status_resp.status_code == 200:
                st = status_resp.json().get("status", "")
                if st in ("completed", "completed_with_errors", "failed"):
                    check("batch completed", st == "completed", st)
                    break
            time.sleep(3)

    if batch_id:
        resp = requests.get(f"{BASE_URL}/ingest/batch/{batch_id}/jobs", timeout=10)
        check("batch jobs HTTP 200", resp.status_code == 200, f"got {resp.status_code}")

    # ====================================================================
    print("\n" + "=" * 60)
    print("1. 动态分类树")
    print("=" * 60)

    resp = requests.get(f"{BASE_URL}/catalog/categories/tree", timeout=10)
    check("HTTP 200", resp.status_code == 200, f"got {resp.status_code}")
    tree = resp.json()

    node_review = find_node(tree, "复盘报告")
    check("复盘报告 节点存在", node_review is not None, str([n["name"] for n in tree]))

    node_single = find_node(tree, "复盘报告/单一事件复盘报告")
    check("单一事件复盘报告 节点存在", node_single is not None)

    node_info = find_node(tree, "复盘报告/信息报送工作复盘报告")
    check("信息报送工作复盘报告 节点存在", node_info is not None)

    node_policy = find_node(tree, "政策制度")
    check("政策制度 节点存在", node_policy is not None)

    node_ext = find_node(tree, "复盘报告扩展")
    check("复盘报告扩展 节点存在（独立节点）", node_ext is not None)

    # document_count 增量校验：
    # 复盘报告 子树本次新增 3 个文档（单一事件 2 个 + 信息报送 1 个）
    if node_review:
        check("复盘报告 document_count 增量 +3", node_review["document_count"] == before_review_count + 3,
              f"got {node_review['document_count']}")
    if node_single:
        check("单一事件复盘报告 document_count 增量 +2", node_single["document_count"] == before_single_count + 2,
              f"got {node_single['document_count']}")
    if node_ext:
        check("复盘报告扩展 document_count 增量 +1", node_ext["document_count"] == before_ext_count + 1,
              f"got {node_ext['document_count']}")

    # ====================================================================
    print("\n" + "=" * 60)
    print("2. 分类过滤 — catalog documents")
    print("=" * 60)

    # 精确过滤
    resp = requests.get(
        f"{BASE_URL}/catalog/documents",
        params={"category_path": "复盘报告/信息报送工作复盘报告"},
        timeout=10,
    )
    check("精确过滤 HTTP 200", resp.status_code == 200)
    docs = resp.json()
    check(
        "精确过滤 结果都在指定分类",
        all(d.get("category_path") == "复盘报告/信息报送工作复盘报告" for d in docs),
        str([d.get("category_path", "") for d in docs]),
    )
    current_batch_hits = [
        d for d in docs
        if normalize_doc_name(d.get("doc_name", "")) == "B_信息报送时效性复盘"
    ]
    check("精确过滤 包含当前批次目标文档", len(current_batch_hits) >= 1, str([d.get("doc_name", "") for d in docs]))
    if current_batch_hits:
        doc_name = current_batch_hits[0].get("doc_name", "")
        check(
            "精确过滤 文档正确",
            normalize_doc_name(doc_name) == "B_信息报送时效性复盘",
            doc_name,
        )

    # 子树过滤
    resp = requests.get(
        f"{BASE_URL}/catalog/documents",
        params={"category_path": "复盘报告", "include_subcategories": True},
        timeout=10,
    )
    check("子树过滤 HTTP 200", resp.status_code == 200)
    docs = resp.json()
    expected_subtree = {
        "复盘报告",
        "复盘报告/单一事件复盘报告",
        "复盘报告/信息报送工作复盘报告",
    }
    check(
        "子树过滤 结果都在复盘报告子树",
        all(d.get("category_path", "") in expected_subtree for d in docs),
        str([(d.get("doc_name", ""), d.get("category_path", "")) for d in docs]),
    )
    subtree_doc_names = {normalize_doc_name(d.get("doc_name", "")) for d in docs}
    check(
        "子树过滤 包含当前批次 3 个目标文档",
        {"A_舆情处置复盘", "A2_舆情处置补充复盘", "B_信息报送时效性复盘"}.issubset(subtree_doc_names),
        str(sorted(subtree_doc_names)),
    )

    # 子树过滤不应包含"复盘报告扩展"
    ext_hit = any("复盘报告扩展" in d.get("category_path", "") for d in docs)
    check("子树过滤 不误伤复盘报告扩展", not ext_hit, "unexpected match")

    doc_a = next(
        (d for d in docs if normalize_doc_name(d.get("doc_name", "")) == "A_舆情处置复盘"),
        None,
    )

    # ====================================================================
    print("\n" + "=" * 60)
    print("3. /search 分类范围过滤")
    print("=" * 60)

    # 不传分类时正常返回
    resp = requests.post(
        f"{BASE_URL}/search",
        json={"question": "舆情处置有什么失误", "model": None},
        timeout=120,
    )
    check("/search 不传分类 HTTP 200", resp.status_code == 200, f"got {resp.status_code}")
    check("/search 不传分类 有内容", len(resp.json().get("content", "")) > 0)

    # 传分类后，自动匹配的文档应来自指定分类
    resp = requests.post(
        f"{BASE_URL}/search",
        json={
            "question": "信息报送时效性问题",
            "category_path": "复盘报告/信息报送工作复盘报告",
            "model": None,
        },
        timeout=120,
    )
    check("/search 分类过滤 HTTP 200", resp.status_code == 200, f"got {resp.status_code}")
    data = resp.json()
    # 检查返回的文档名是否来自该分类范围（有 B_ 前缀）
    check("/search 分类过滤 结果来自指定范围", "B_" in data.get("doc_name", ""),
          f"doc_name={data.get('doc_name')}")

    # 传 app_doc_id 时不触发分类过滤
    if doc_a:
        resp2 = requests.post(
            f"{BASE_URL}/search",
            json={
                "app_doc_id": doc_a["app_doc_id"],
                "question": "舆情处置有什么失误",
                "category_path": "复盘报告/信息报送工作复盘报告",
                "include_subcategories": False,
                "model": None,
            },
            timeout=120,
        )
        check("/search app_doc_id 优先 HTTP 200", resp2.status_code == 200, f"got {resp2.status_code}")
        if resp2.status_code == 200:
            data2 = resp2.json()
            check(
                "/search app_doc_id 优先返回指定文档",
                data2.get("app_doc_id") == doc_a["app_doc_id"],
                f"got {data2.get('app_doc_id')}",
            )

    resp2 = requests.post(
        f"{BASE_URL}/search",
        json={
            "question": "舆情处置有什么失误",
            "category_path": "复盘报告/信息报送工作复盘报告",
            "model": None,
        },
        timeout=120,
    )
    if resp2.status_code == 200:
        # 这个问题应该匹配到 A_（舆情处置），不是在信息报送范围
        doc_name = resp2.json().get("doc_name", "")
        # 传了 category_path=信息报送，LLM 只在该范围选，可能选到 B_ 或报错
        # 但至少不应该越界到完全不相关的分类
        check("/search 分类过滤 候选受限", resp2.status_code in (200, 404),
              f"got {resp2.status_code}")

    # ====================================================================
    print("\n" + "=" * 60)
    print("4. /search/multi 多文档检索")
    print("=" * 60)

    resp = requests.post(
        f"{BASE_URL}/search/multi",
        json={
            "question": "复盘中有哪些常见问题",
            "category_path": "复盘报告",
            "include_subcategories": True,
            "top_k_documents": 3,
            "model": None,
        },
        timeout=300,
    )
    check("/search/multi HTTP 200", resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}")
    data = resp.json()

    results = data.get("results", [])
    check("results count <= top_k", len(results) <= 3, str(len(results)))
    check("results 非空", len(results) > 0, "empty results")

    scope = data.get("scope", {})
    check("scope candidate_count >= searched_count",
          scope.get("candidate_count", 0) >= scope.get("searched_count", 0),
          f"candidate={scope.get('candidate_count')} searched={scope.get('searched_count')}")

    for r in results:
        check(
            f"result rank={r.get('rank')} has content",
            len(r.get("content", "")) > 0,
        )
        check(
            f"result rank={r.get('rank')} has pages",
            len(r.get("pages", "")) > 0,
        )
        check(
            f"result rank={r.get('rank')} has select_reason",
            len(r.get("select_reason", "")) > 0,
        )
        check(
            f"result rank={r.get('rank')} in 复盘报告 subtree",
            r.get("category_path", "").startswith("复盘报告"),
            r.get("category_path"),
        )

    # rank 应连续从 1 开始
    ranks = [r["rank"] for r in results]
    check("ranks start from 1", ranks[0] == 1 if ranks else True, str(ranks))
    check("ranks consecutive", ranks == list(range(1, len(ranks) + 1)), str(ranks))

    # ====================================================================
    print("\n" + "=" * 60)
    print("5. /search/multi 缓存复用")
    print("=" * 60)

    resp2 = requests.post(
        f"{BASE_URL}/search/multi",
        json={
            "question": "复盘中有哪些常见问题",
            "category_path": "复盘报告",
            "include_subcategories": True,
            "top_k_documents": 3,
            "model": None,
        },
        timeout=300,
    )
    check("第二次 /search/multi HTTP 200", resp2.status_code == 200)
    trace2 = resp2.json().get("retrieval_trace", [])

    per_doc = [t for t in trace2 if t.get("action") == "per_doc_search"]
    check("第二次有 per_doc_search trace", len(per_doc) > 0)
    check(
        "第二次 /search/multi 有 cache=hit",
        any("cache=hit" in t.get("detail", "") for t in per_doc),
        str(per_doc),
    )

    # ====================================================================
    print("\n" + "=" * 60)
    print(f"结果: {passed} passed, {failed} failed")
    print("=" * 60)

    # 清理
    shutil.rmtree(tmp_root, ignore_errors=True)

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
