from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import mammoth

from app.core.settings import PROJECT_ROOT
from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import IngestRequest, IngestResponse
from services.pageindex_service import get_document_metadata, index_document


RAW_ROOT = PROJECT_ROOT / "data" / "raw"


def _has_markdown_headers(text: str) -> bool:
    return bool(re.search(r"^#{1,6}\s+", text, re.MULTILINE))


def _detect_real_format(file_path: Path) -> str:
    """通过文件头检测实际格式，处理扩展名错误的情况。"""
    with open(file_path, "rb") as f:
        header = f.read(4)
    if header[:2] == b"PK":
        return "docx"  # ZIP 格式 = .docx
    if header[:4] == b"\xd0\xcf\x11\xe0":
        return "doc"  # OLE2 格式 = 旧版 .doc
    return ""


def _convert_word_to_text(file_path: Path, raw_dir: Path) -> str:
    """Use LibreOffice text export as a fallback when mammoth loses headings."""
    if not shutil.which("libreoffice"):
        return ""

    text_dir = raw_dir / "text"
    text_dir.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["libreoffice", "--headless", "--convert-to", "txt", "--outdir", str(text_dir), str(file_path)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    candidates = sorted(
        text_dir.glob("*.txt"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise RuntimeError(
            "libreoffice 未生成 txt 文件。\n"
            f"stdout: {result.stdout.decode(errors='ignore')}\n"
            f"stderr: {result.stderr.decode(errors='ignore')}"
        )
    return candidates[0].read_text(encoding="utf-8-sig", errors="ignore")


def _plain_text_to_markdown(text: str) -> str:
    """Infer a basic markdown hierarchy from plain text report headings."""
    chinese_heading = re.compile(r"^([一二三四五六七八九十]{1,3})、(.+)$")
    numeric_heading = re.compile(r"^(\d+(?:\.\d+)*)[.、]\s*(.+)$")
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]

    output: list[str] = []
    saw_heading = False
    first_content_used = False
    for line in lines:
        if not line:
            output.append("")
            continue

        chinese_match = chinese_heading.match(line)
        if chinese_match and len(line) <= 80:
            output.append(f"\n# {line}\n")
            saw_heading = True
            first_content_used = True
            continue

        numeric_match = numeric_heading.match(line)
        if numeric_match and len(line) <= 80 and line.rstrip().endswith((":", "：")):
            output.append(f"\n## {line}\n")
            saw_heading = True
            first_content_used = True
            continue

        if not first_content_used and len(line) <= 60:
            output.append(f"# {line}\n")
            first_content_used = True
            saw_heading = True
            continue

        output.append(line)

    md_text = "\n".join(output).strip()
    return md_text if saw_heading else text.strip()


def ingest_document(
    payload: IngestRequest,
    app_doc_id: str | None = None,
    batch_id: str = "",
    source_root: str = "",
    relative_path: str = "",
    category_path: str = "",
) -> IngestResponse:
    """入库文档。

    Args:
        payload: 入库请求
        app_doc_id: 可选，异步任务预生成的 app_doc_id。不传则自动生成。
        batch_id: 可选，批量入库批次 ID。
        source_root: 可选，批量入库扫描根目录。
        relative_path: 可选，文件在根目录下的相对路径。
        category_path: 可选，从相对路径推导的目录分类。
    """
    source_path = Path(payload.source_path).expanduser().resolve()
    if not source_path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    doc_type = (payload.doc_type or source_path.suffix.lstrip(".")).lower()
    if doc_type not in {"pdf", "md", "markdown", "docx", "doc"}:
        raise ValueError(f"Unsupported document type: {doc_type}")

    # 检测实际格式，处理扩展名错误（如 .docx 实际是 .doc）
    if doc_type in {"docx", "doc"}:
        real_format = _detect_real_format(source_path)
        if real_format and real_format != doc_type:
            doc_type = real_format

    if app_doc_id is None:
        app_doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    raw_dir = RAW_ROOT / app_doc_id
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / source_path.name
    shutil.copy2(source_path, raw_path)

    # docx/doc → 先转 markdown，再走 SDK 的 md 入库流程
    index_path = raw_path
    if doc_type in {"docx", "doc"}:
        convert_path = raw_path
        text_fallback_path = raw_path

        # .doc 旧格式需要先转成 .docx
        if doc_type == "doc":
            if shutil.which("libreoffice"):
                # Convert in a separate directory so mislabeled OLE files like
                # "foo.docx" do not collide with the generated "foo.docx".
                convert_input = raw_path
                if raw_path.suffix.lower() != ".doc":
                    convert_input = raw_dir / f"{source_path.stem}.doc"
                    shutil.copy2(raw_path, convert_input)
                text_fallback_path = convert_input

                converted_dir = raw_dir / "converted"
                converted_dir.mkdir(parents=True, exist_ok=True)
                result = subprocess.run(
                    ["libreoffice", "--headless", "--convert-to", "docx",
                     "--outdir", str(converted_dir), str(convert_input)],
                    check=True, capture_output=True, timeout=120,
                )
                docx_candidates = sorted(
                    converted_dir.glob("*.docx"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if not docx_candidates:
                    raise RuntimeError(
                        "libreoffice 未生成 docx 文件。\n"
                        f"stdout: {result.stdout.decode(errors='ignore')}\n"
                        f"stderr: {result.stderr.decode(errors='ignore')}"
                    )
                convert_path = docx_candidates[0]
            elif shutil.which("antiword"):
                md_path = raw_dir / f"{source_path.stem}.md"
                result = subprocess.run(
                    ["antiword", str(raw_path)],
                    capture_output=True, text=True, timeout=60,
                )
                md_path.write_text(result.stdout, encoding="utf-8")
                index_path = md_path
                convert_path = None
            else:
                raise RuntimeError(
                    "服务器不支持 .doc 格式，请安装 libreoffice 或 antiword:\n"
                    "  yum install -y libreoffice-core\n"
                    "  或 yum install -y antiword"
                )

        if convert_path:
            # 配置 style map，覆盖中英文标题样式
            style_map = """
                p[style-name='Heading 1'] => h1:fresh
                p[style-name='Heading 2'] => h2:fresh
                p[style-name='Heading 3'] => h3:fresh
                p[style-name='Heading 4'] => h4:fresh
                p[style-name='Heading 5'] => h5:fresh
                p[style-name='Heading 6'] => h6:fresh
                p[style-name='heading 1'] => h1:fresh
                p[style-name='heading 2'] => h2:fresh
                p[style-name='heading 3'] => h3:fresh
                p[style-name='heading 4'] => h4:fresh
                p[style-name='heading 5'] => h5:fresh
                p[style-name='heading 6'] => h6:fresh
                p[style-name='标题 1'] => h1:fresh
                p[style-name='标题 2'] => h2:fresh
                p[style-name='标题 3'] => h3:fresh
                p[style-name='标题 4'] => h4:fresh
                p[style-name='标题 5'] => h5:fresh
                p[style-name='标题 6'] => h6:fresh
                p[style-name='标题1'] => h1:fresh
                p[style-name='标题2'] => h2:fresh
                p[style-name='标题3'] => h3:fresh
                p[style-name='标题4'] => h4:fresh
                p[style-name='标题5'] => h5:fresh
                p[style-name='标题6'] => h6:fresh
                p[style-name='Heading1'] => h1:fresh
                p[style-name='Heading2'] => h2:fresh
                p[style-name='Heading3'] => h3:fresh
                p[style-name='Heading4'] => h4:fresh
                p[style-name='Heading5'] => h5:fresh
                p[style-name='Heading6'] => h6:fresh
                r[style-name='Strong'] => strong
                p[style-name='List Paragraph'] => p
            """
            with open(convert_path, "rb") as f:
                md_result = mammoth.convert_to_markdown(f, style_map=style_map)
            md_text = md_result.value

            # 兜底：如果 markdown 中没有 # 标题，用 HTML 输出解析
            if not _has_markdown_headers(md_text):
                with open(convert_path, "rb") as f:
                    html_result = mammoth.convert_to_html(f, style_map=style_map)
                html_text = html_result.value
                # 从 HTML 中提取标题转为 markdown
                for level in range(1, 7):
                    tag = f"h{level}"
                    prefix = "#" * level
                    html_text = re.sub(
                        rf'<{tag}[^>]*>(.*?)</{tag}>',
                        lambda m, p=prefix: f"\n{p} {m.group(1).strip()}\n",
                        html_text,
                        flags=re.IGNORECASE,
                    )
                # 清理其他 HTML 标签
                html_text = re.sub(r'<[^>]+>', '', html_text)
                md_text = html_text.strip()

            # 旧版 .doc 经 docx 中转后可能丢失段落层级；LibreOffice 的 txt
            # 导出通常能保留换行，再从中文报告标题中推断 markdown 标题。
            if not _has_markdown_headers(md_text):
                plain_text = _convert_word_to_text(text_fallback_path, raw_dir)
                if plain_text:
                    md_text = _plain_text_to_markdown(plain_text)

            index_path = raw_dir / f"{source_path.stem}.md"
            index_path.write_text(md_text, encoding="utf-8")

    pageindex_doc_id = index_document(index_path)
    metadata = get_document_metadata(pageindex_doc_id)
    doc_name = payload.doc_name or metadata.get("doc_name") or source_path.name

    with session_scope() as session:
        row = DocumentRecord(
            app_doc_id=app_doc_id,
            pageindex_doc_id=pageindex_doc_id,
            doc_name=doc_name,
            doc_type=doc_type,
            source_path=str(source_path),
            raw_path=str(raw_path),
            source_department=payload.source_department,
            security_level=payload.security_level,
            tags_json=json.dumps(payload.tags, ensure_ascii=False),
            version=payload.version,
            owner=payload.owner,
            status="completed",
            batch_id=batch_id,
            source_root=source_root,
            relative_path=relative_path,
            category_path=category_path,
        )
        session.add(row)

    return IngestResponse(
        app_doc_id=app_doc_id,
        pageindex_doc_id=pageindex_doc_id,
        doc_name=doc_name,
        doc_type=doc_type,
        raw_path=str(raw_path),
        status="completed",
    )
