# -*- coding: utf-8 -*-
"""豆包工作模式逆向网关。

把豆包桌面客户端「工作模式」的 /chat/completion 协议包装成三协议兼容接口：
  /v1/chat/completions  /v1/responses  /v1/messages

模型目录**动态发现**（与客户端里可选的工作模式模型保持一致）。
"""
from .models import CATALOG, ModelEntry
from .protocol import (
    Identity, StreamState, Workspace,
    build_payload, canonical, default_model, parse_sse, resolve_model,
)

__version__ = "2.0.0"

__all__ = [
    "CATALOG", "ModelEntry", "Identity", "StreamState", "Workspace",
    "build_payload", "canonical", "default_model", "parse_sse", "resolve_model",
    "__version__",
]
