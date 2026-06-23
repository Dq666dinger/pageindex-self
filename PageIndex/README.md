# PageIndex Local KB Service

基于 PageIndex SDK 的本地知识库服务，提供文档索引和纯知识检索能力。

## 架构

```
┌─────────────────────────────────────────────────────────────┐
│                    FastAPI 服务                              │
├─────────────────────────────────────────────────────────────┤
│  POST /ingest    →  入库索引                                 │
│  GET  /catalog   →  文档目录                                 │
│  POST /search    →  纯检索（返回原文片段）                    │
│  POST /ask       →  问答（检索+生成答案）                     │
│  GET  /audit     →  审计记录                                 │
│  GET  /health    →  健康检查                                 │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                    PageIndex SDK                             │
│  index() / get_document_structure() / get_page_content()    │
└─────────────────────────────────────────────────────────────┘
```

## 快速开始

### 环境要求

- Python 3.11+
- Conda (推荐)

### 安装

```bash
# 创建 conda 环境
conda env create -f environment.yml
conda activate pageindex311

# 配置 API Key
cp config/.env.example config/.env
# 编辑 config/.env，填入 DEEPSEEK_API_KEY
```

### 启动

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8011 --reload --reload-exclude data
```

访问 http://127.0.0.1:8011/docs 查看 API 文档。

---

## API 接口

### 1. 健康检查

```bash
GET /health
```

### 2. 入库索引

```bash
POST /ingest
Content-Type: application/json

{
    "source_path": "C:/path/to/document.pdf",
    "doc_name": "文档名称",
    "doc_type": "pdf"
}
```

**响应：**
```json
{
    "app_doc_id": "doc-xxx",
    "pageindex_doc_id": "...",
    "doc_name": "文档名称",
    "status": "indexed"
}
```

### 3. 文档目录

```bash
GET /catalog/documents
```

### 4. 纯检索（推荐）

```bash
POST /search
Content-Type: application/json

{
    "app_doc_id": "doc-xxx",      // 可选，不传则自动匹配最相关文档
    "question": "问题内容"
}
```

**响应：**
```json
{
    "app_doc_id": "doc-xxx",
    "doc_name": "文档名称",
    "question": "问题内容",
    "pages": "24",
    "section": "章节标题",
    "content": "纯文本内容，可直接注入 prompt",
    "select_reason": "选页理由",
    "retrieval_trace": [...],
    "latency_ms": 5200,
    "model": "deepseek/deepseek-v4-flash"
}
```

### 5. 问答

```bash
POST /ask
Content-Type: application/json

{
    "session_id": "test",
    "app_doc_id": "doc-xxx",
    "question": "问题内容"
}
```

### 6. 审计记录

```bash
GET /audit/records
```

---

## Agent 调用示例

```python
import requests

PAGEINDEX_URL = "http://pageindex-server:8011"

# 单文档搜索
def search_document(doc_id: str, question: str) -> str:
    resp = requests.post(f"{PAGEINDEX_URL}/search", json={
        "app_doc_id": doc_id,
        "question": question
    })
    return resp.json()["content"]

# 多文档搜索（自动匹配）
def search_auto(question: str) -> dict:
    resp = requests.post(f"{PAGEINDEX_URL}/search", json={
        "question": question
    })
    return resp.json()

# 使用
evidence = search_document("doc-xxx", "White检验的结论是什么")
# evidence 是纯文本，可直接注入 Agent prompt
```

---

## 项目结构

```
PageIndex/
├── app/                    # FastAPI 应用
│   ├── api/routes/         # API 路由
│   ├── core/               # 配置、日志
│   ├── db.py               # 数据库
│   ├── models.py           # 数据模型
│   ├── schemas.py          # Pydantic schemas
│   └── main.py             # 入口
├── config/                 # 配置文件
├── data/                   # 数据目录（SQLite、PageIndex workspace）
├── PageIndex/              # PageIndex SDK（可替换）
├── services/               # 业务逻辑层
│   ├── pageindex_service.py  # SDK 接口层
│   ├── search_service.py     # 纯检索逻辑
│   ├── ask_service.py        # 问答逻辑
│   ├── ingest_service.py     # 入库逻辑
│   ├── catalog_service.py    # 目录逻辑
│   └── audit_service.py      # 审计逻辑
├── vendor/                 # 上游依赖
├── environment.yml         # Conda 环境
└── README.md
```

---

## SDK 升级

PageIndex SDK 支持热替换，只需替换 `PageIndex/` 目录即可：

```bash
# 1. 备份旧版本
mv PageIndex PageIndex.bak

# 2. 放入新版本
cp -r /path/to/new-pageindex PageIndex

# 3. 重启服务
python -m uvicorn app.main:app --host 127.0.0.1 --port 8011 --reload --reload-exclude data
```

其他代码无需修改。

---

## 配置

配置文件：`config/.env`

```env
# DeepSeek API
DEEPSEEK_API_KEY=your_api_key
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1

# 模型配置
LOCAL_MODEL_NAME=deepseek/deepseek-v4-flash

# 数据目录
SQLITE_PATH=data/db/pageindex_local.sqlite3
PAGEINDEX_WORKSPACE=data/pageindex_workspace
```

---

## 许可证

私有项目
