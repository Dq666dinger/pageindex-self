from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str
    app_name: str
    environment: str
    sqlite_path: str
    pageindex_upstream_path: str
    pageindex_workspace_path: str


class IngestRequest(BaseModel):
    source_path: str
    doc_name: str | None = None
    doc_type: str | None = None
    source_department: str = ""
    security_level: str = "内部"
    tags: list[str] = Field(default_factory=list)
    version: str = "1.0"
    owner: str = ""


class IngestResponse(BaseModel):
    app_doc_id: str
    pageindex_doc_id: str
    doc_name: str
    doc_type: str
    raw_path: str
    status: str


class IngestJobResponse(BaseModel):
    """异步入库任务提交响应"""
    job_id: str
    app_doc_id: str
    status: str
    status_url: str


class IngestJobStatusResponse(BaseModel):
    """异步入库任务状态响应"""
    job_id: str
    app_doc_id: str
    pageindex_doc_id: str | None = None
    doc_name: str | None = None
    doc_type: str | None = None
    raw_path: str | None = None
    status: str
    progress_message: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    latency_ms: int = 0


class CatalogRecord(BaseModel):
    app_doc_id: str
    pageindex_doc_id: str
    doc_name: str
    doc_type: str
    source_path: str
    source_department: str
    security_level: str
    tags: list[str]
    version: str
    owner: str
    status: str
    batch_id: str = ""
    source_root: str = ""
    relative_path: str = ""
    category_path: str = ""


class AskRequest(BaseModel):
    session_id: str
    app_doc_id: str
    question: str
    user_id: str = ""
    user_role: str = ""
    return_retrieval_trace: bool = True
    model: str | None = None


class AskResponse(BaseModel):
    session_id: str
    app_doc_id: str
    answer: str
    selected_pages: str
    citations: list[dict[str, Any]]
    retrieval_trace: list[dict[str, Any]]
    latency_ms: int
    model: str


class AuditResponse(BaseModel):
    id: int
    session_id: str
    app_doc_id: str
    question: str
    selected_pages: str
    latency_ms: int
    model: str


class SearchRequest(BaseModel):
    """纯检索请求 - 只返回相关文档片段，不生成答案。"""

    app_doc_id: str | None = Field(None, description="应用侧文档ID，不传则自动匹配最相关文档")
    question: str = Field(..., description="检索问题")
    model: str | None = Field(None, description="覆盖默认选页模型 (可选)")
    category_path: str | None = Field(None, description="按分类范围过滤（仅在未传 app_doc_id 时生效）")
    include_subcategories: bool = Field(False, description="是否包含子分类")


class SearchResponse(BaseModel):
    """纯检索响应 - 返回选中页码、章节、原文。"""

    app_doc_id: str = Field(..., description="应用侧文档ID")
    doc_name: str = Field(..., description="文档名称")
    question: str = Field(..., description="回显问题")
    pages: str = Field(..., description="选中页码范围，如 '15-18'")
    section: str = Field(..., description="覆盖该页码范围的章节标题")
    content: str = Field(..., description="选中页码的原文内容（纯文本）")
    select_reason: str = Field(..., description="选页理由")
    retrieval_trace: list[dict[str, Any]] = Field(default_factory=list, description="检索步骤追踪")
    latency_ms: int = Field(..., description="耗时(毫秒)")
    model: str = Field(..., description="使用的选页模型")


# ---------------------------------------------------------------------------
# P2 分类树 + 多文档检索 Schema
# ---------------------------------------------------------------------------


class CategoryTreeNode(BaseModel):
    """动态分类树节点。从 documents.category_path 构建。"""

    name: str = Field(..., description="分类名")
    path_name: str = Field(..., description="完整分类路径")
    document_count: int = Field(0, description="该节点子树内文档总数")
    children: list["CategoryTreeNode"] = Field(default_factory=list)


class MultiSearchRequest(BaseModel):
    """多文档检索请求。"""

    question: str = Field(..., description="检索问题")
    category_path: str | None = Field(None, description="按分类范围过滤")
    include_subcategories: bool = Field(False, description="是否包含子分类")
    top_k_documents: int = Field(5, ge=1, le=10, description="最多返回几个文档")
    model: str | None = Field(None, description="覆盖默认选页模型 (可选)")


class MultiSearchScope(BaseModel):
    """检索范围摘要。"""

    category_path: str = ""
    candidate_count: int = 0
    searched_count: int = 0


class MultiSearchSnippet(BaseModel):
    """单个文档的检索结果。"""

    rank: int
    app_doc_id: str
    doc_name: str
    category_path: str
    pages: str
    section: str
    content: str
    select_reason: str


class MultiSearchResponse(BaseModel):
    """多文档检索响应。"""

    question: str
    scope: MultiSearchScope
    results: list[MultiSearchSnippet]
    retrieval_trace: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: int = 0
    model: str = ""


# ---------------------------------------------------------------------------
# 批量入库 Schema
# ---------------------------------------------------------------------------


class BatchIngestRequest(BaseModel):
    """批量入库请求。支持 dry_run 预览和正式提交两种模式。"""

    source_root: str = Field(..., description="服务所在机器可访问的目录路径")
    recursive: bool = Field(True, description="是否递归扫描子目录")
    patterns: list[str] = Field(
        default_factory=lambda: ["*.pdf", "*.doc", "*.docx", "*.md", "*.markdown"],
        description="文件匹配规则",
    )
    category_depth: int = Field(1, ge=0, description="从相对路径前 N 层生成 category_path")
    dry_run: bool = Field(False, description="true 时只扫描预览，不创建入库 job")
    source_department: str = ""
    security_level: str = "内部"
    tags: list[str] = Field(default_factory=list)
    owner: str = ""
    version: str = "1.0"


class BatchIngestResponse(BaseModel):
    """批量入库响应。dry_run=true 时含 items 预览；dry_run=false 时含 batch_id。"""

    batch_id: str | None = None
    status: str
    source_root: str
    total_count: int = 0
    queued_count: int = 0
    skipped_count: int = 0
    status_url: str = ""
    jobs_url: str = ""
    items: list["ScannedFileItem"] = Field(default_factory=list)


class ScannedFileItem(BaseModel):
    """dry-run 预览中的单个文件信息。"""

    source_path: str
    relative_path: str
    category_path: str
    doc_type: str


class BatchStatusResponse(BaseModel):
    """批次进度响应。计数字段从 ingest_jobs 实时聚合。"""

    batch_id: str
    status: str
    source_root: str
    total_count: int = 0
    queued_count: int = 0
    processing_count: int = 0
    completed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    error_message: str = ""
    created_at: str = ""
    started_at: str = ""
    finished_at: str = ""


class BatchJobRecord(BaseModel):
    """批次内单个文件状态。"""

    job_id: str
    app_doc_id: str
    pageindex_doc_id: str | None = None
    status: str
    source_path: str
    relative_path: str
    category_path: str
    doc_name: str
    doc_type: str
    error_type: str = ""
    error_message: str = ""
    latency_ms: int = 0


# ---------------------------------------------------------------------------
# P3 文档治理 + 结构诊断 Schema
# ---------------------------------------------------------------------------


class DocumentPatchRequest(BaseModel):
    """文档元数据修正请求。仅允许修改应用侧元数据，禁止修改 version 和路径字段。"""

    doc_name: str | None = None
    category_path: str | None = None
    tags: list[str] | None = None
    source_department: str | None = None
    security_level: str | None = None
    owner: str | None = None
    status: str | None = None  # 仅允许 "completed" / "disabled"


class DocumentStructureSummary(BaseModel):
    """文档结构树统计摘要。"""

    root_node_count: int = Field(0, description="顶层节点数")
    total_node_count: int = Field(0, description="节点总数")
    max_depth: int = Field(0, description="最大深度")
    index_mode: str = Field("unknown", description="page / line / mixed / unknown")


class DocumentStructureResponse(BaseModel):
    """文档结构树诊断响应。"""

    app_doc_id: str
    pageindex_doc_id: str
    doc_name: str
    doc_type: str
    status: str
    category_path: str
    summary: DocumentStructureSummary
    structure_tree: list[dict[str, Any]] = Field(default_factory=list)
