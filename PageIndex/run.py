"""启动脚本 — 最朴素的方式，只需 python run.py"""

import uvicorn
from app.core.settings import get_settings

if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=(settings.environment == "dev"),
    )
