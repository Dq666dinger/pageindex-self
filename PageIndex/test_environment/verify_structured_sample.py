from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.db import init_db  # noqa: E402
from app.schemas import IngestRequest  # noqa: E402
from services.ingest_service import ingest_document  # noqa: E402
from services.pageindex_service import get_document_structure  # noqa: E402


SAMPLE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>结构化样本文档</title>
</head>
<body>
  <h1>结构化样本文档</h1>
  <p>这是一个用于验证 Word 转 Markdown 再到 PageIndex 结构树效果的样本。</p>

  <h1>第一章 项目概览</h1>
  <h2>1.1 项目目标</h2>
  <p>验证在层级清晰的 Word 文档中，系统能否稳定提取结构树。</p>
  <h2>1.2 验证范围</h2>
  <p>覆盖 docx 和 doc 两条入库路径。</p>

  <h1>第二章 数据准备</h1>
  <h2>2.1 数据来源</h2>
  <p>数据来源为人工构造的章节化内容。</p>
  <h2>2.2 字段设计</h2>
  <h3>2.2.1 用户字段</h3>
  <p>包括用户编号、用户等级、访问次数。</p>
  <h3>2.2.2 商品字段</h3>
  <p>包括商品编号、商品类别、成交金额。</p>
  <h2>2.3 清洗策略</h2>
  <p>统一编码、清理缺失值、保留层级标题。</p>

  <h1>第三章 方法设计</h1>
  <h2>3.1 分析框架</h2>
  <p>采用采集、建模、评估三段式流程。</p>
  <h2>3.2 评估指标</h2>
  <h3>3.2.1 准确率</h3>
  <p>用于评估分类正确程度。</p>
  <h3>3.2.2 召回率</h3>
  <p>用于评估目标样本覆盖程度。</p>

  <h1>第四章 结果结论</h1>
  <h2>4.1 关键发现</h2>
  <p>结构鲜明时，系统应返回层级清晰的标题树。</p>
  <h2>4.2 后续动作</h2>
  <p>若结构树正常，则说明主要问题在原始文档结构，而非链路本身。</p>
</body>
</html>
"""


def flatten_titles(nodes: list[dict[str, Any]]) -> list[str]:
    titles: list[str] = []

    def visit(items: list[dict[str, Any]]) -> None:
        for item in items:
            title = item.get("title")
            if title:
                titles.append(str(title))
            children = item.get("nodes") or []
            if children:
                visit(children)

    visit(nodes)
    return titles


def convert_with_libreoffice(source_path: Path, out_dir: Path, convert_to: str, extension: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    before = {p.resolve() for p in out_dir.glob(f"*.{extension}")}
    result = subprocess.run(
        ["libreoffice", "--headless", "--convert-to", convert_to, "--outdir", str(out_dir), str(source_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    after = [p.resolve() for p in out_dir.glob(f"*.{extension}") if p.resolve() not in before]
    if not after:
        candidates = sorted(out_dir.glob(f"*.{extension}"), key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            return candidates[0]
        raise RuntimeError(
            f"libreoffice did not create a .{extension} file.\nstdout={result.stdout}\nstderr={result.stderr}"
        )
    return Path(sorted(after, key=lambda p: p.stat().st_mtime, reverse=True)[0])


def ingest_and_summarize(path: Path) -> dict[str, Any]:
    started = time.perf_counter()
    response = ingest_document(IngestRequest(source_path=str(path), doc_name=path.name))
    structure = get_document_structure(response.pageindex_doc_id)
    titles = flatten_titles(structure)
    return {
        "file": path.name,
        "app_doc_id": response.app_doc_id,
        "pageindex_doc_id": response.pageindex_doc_id,
        "doc_type": response.doc_type,
        "node_count": len(titles),
        "top_titles": titles[:16],
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }


def main() -> int:
    init_db()

    if not shutil.which("libreoffice"):
        print("LIBREOFFICE_MISSING")
        return 1

    generated_dir = PROJECT_ROOT / "test_environment" / "generated_structured_sample"
    generated_dir.mkdir(parents=True, exist_ok=True)

    html_path = generated_dir / "structured_sample.html"
    html_path.write_text(SAMPLE_HTML, encoding="utf-8")

    results: list[dict[str, Any]] = []

    docx_path = convert_with_libreoffice(
        html_path,
        generated_dir / "docx",
        "docx:MS Word 2007 XML",
        "docx",
    )
    results.append({"kind": "docx", "conversion_path": str(docx_path)})

    try:
        doc_path = convert_with_libreoffice(docx_path, generated_dir / "doc", "doc:MS Word 97", "doc")
    except Exception as exc:
        doc_path = None
        results.append({"kind": "doc", "conversion_error": f"{type(exc).__name__}: {exc}"})
    else:
        results.append({"kind": "doc", "conversion_path": str(doc_path)})

    exit_code = 0

    for candidate in [docx_path, doc_path]:
        if candidate is None:
            continue
        print(f"\nINGEST_START {candidate.name}")
        try:
            result = ingest_and_summarize(candidate)
            print("INGEST_RESULT " + json.dumps(result, ensure_ascii=False))
            if result["node_count"] == 0:
                exit_code = 2
        except Exception as exc:
            error = {
                "file": candidate.name,
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            print("INGEST_ERROR " + json.dumps(error, ensure_ascii=False))
            exit_code = 1

    print("\nCONVERSION_RESULT " + json.dumps(results, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
