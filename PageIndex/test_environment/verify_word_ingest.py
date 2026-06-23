from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.schemas import IngestRequest  # noqa: E402
from app.db import init_db  # noqa: E402
from services.ingest_service import ingest_document  # noqa: E402
from services.pageindex_service import get_document_structure  # noqa: E402


def default_material_dir() -> Path:
    dirname = "".join(chr(c) for c in [0x4E09, 0x521B, 0x8D5B, 0x9879, 0x76EE])
    return Path("/mnt/c/Users/lenovo/Desktop") / dirname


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


def iter_word_files(material_dir: Path, match: str | None) -> list[Path]:
    files = [
        p
        for p in material_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".doc", ".docx"}
    ]
    if match:
        files = [p for p in files if match in p.name]
    return sorted(files, key=lambda p: p.name)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--material-dir", type=Path, default=default_material_dir())
    parser.add_argument("--match", default=None)
    args = parser.parse_args()

    init_db()

    material_dir = args.material_dir
    print(f"material_dir={material_dir}")
    if not material_dir.exists():
        print("material_dir_missing")
        return 1

    files = iter_word_files(material_dir, args.match)
    print(f"word_file_count={len(files)}")
    if not files:
        return 1

    exit_code = 0
    for path in files:
        started = time.perf_counter()
        print(f"\nINGEST_START {path.name}")
        try:
            response = ingest_document(IngestRequest(source_path=str(path), doc_name=path.name))
            structure = get_document_structure(response.pageindex_doc_id)
            titles = flatten_titles(structure)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            result = {
                "file": path.name,
                "app_doc_id": response.app_doc_id,
                "pageindex_doc_id": response.pageindex_doc_id,
                "doc_type": response.doc_type,
                "node_count": len(titles),
                "top_titles": titles[:12],
                "elapsed_ms": elapsed_ms,
            }
            print("INGEST_RESULT " + json.dumps(result, ensure_ascii=False))
            if not titles:
                exit_code = 2
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            error = {
                "file": path.name,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "elapsed_ms": elapsed_ms,
            }
            print("INGEST_ERROR " + json.dumps(error, ensure_ascii=False))
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
