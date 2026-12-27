from __future__ import annotations

import json
import threading

from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING, Literal

from backend.common.exception import errors
from backend.core.path_conf import STATIC_DIR

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from onnxruntime import InferenceSession
    from tokenizers import CompiledTokenizer, Padding

_REQUIRED_TOKENIZER_FILES = ('tokenizer.json', 'tokenizer_config.json')


@dataclass(frozen=True)
class _OnnxModel:
    """向量模型的仓库、权重和池化配置"""

    repo: str
    weight: str
    size_gb: float
    pooling: Literal['cls', 'mean']
    normalize: bool = True
    external_data: tuple[str, ...] = ()


# 沿用 FastEmbed 的权重、池化及归一化规则，兼容知识库已存向量
_ONNX_MODELS = {
    'BAAI/bge-small-zh-v1.5': _OnnxModel('Qdrant/bge-small-zh-v1.5', 'model_optimized.onnx', 0.09, 'cls'),
    'jinaai/jina-embeddings-v2-base-zh': _OnnxModel(
        'jinaai/jina-embeddings-v2-base-zh', 'onnx/model.onnx', 0.64, 'mean'
    ),
    'intfloat/multilingual-e5-large': _OnnxModel(
        'Qdrant/multilingual-e5-large-onnx',
        'model.onnx',
        2.24,
        'mean',
        normalize=False,
        external_data=('model.onnx_data',),
    ),
    'BAAI/bge-small-en-v1.5': _OnnxModel('Qdrant/bge-small-en-v1.5-onnx-Q', 'model_optimized.onnx', 0.13, 'cls'),
    'sentence-transformers/all-MiniLM-L6-v2': _OnnxModel('Qdrant/all-MiniLM-L6-v2-onnx', 'model.onnx', 0.09, 'mean'),
}
ONNX_EMBEDDING_MODELS = tuple(_ONNX_MODELS)


@dataclass(frozen=True)
class _OnnxEngine:
    """可复用的本地模型会话和分词器"""

    snapshot: Path
    session: InferenceSession
    tokenizer: CompiledTokenizer
    padding: Padding
    input_names: frozenset[str]
    model: _OnnxModel

    def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        """
        执行单批 ONNX 推理并按模型规则将输出转换为向量

        :param texts: 当前批次文本
        :return:
        """
        import numpy as np

        encoded = self.tokenizer.encode_batch(list(texts), padding=self.padding)
        input_ids = np.asarray([item.ids for item in encoded], dtype=np.int64)
        mask = np.asarray([item.attention_mask for item in encoded], dtype=np.int64)
        tensors = {'input_ids': input_ids, 'attention_mask': mask, 'token_type_ids': np.zeros_like(input_ids)}
        embeddings = self.session.run(None, {name: tensors[name] for name in self.input_names})[0]
        if not isinstance(embeddings, np.ndarray) or embeddings.ndim not in (2, 3):
            raise ValueError('ONNX 向量模型应返回二维句向量或三维词向量')
        dtype = embeddings.dtype
        if embeddings.ndim == 3 and self.model.pooling == 'mean':
            pooled = np.sum(embeddings, axis=1, where=mask[:, :, None].astype(bool), dtype=np.float64)
            embeddings = pooled / np.maximum(mask.sum(axis=1, keepdims=True), 1e-9)
        elif embeddings.ndim == 3:
            embeddings = embeddings[:, 0]
        if self.model.normalize:
            if embeddings.dtype == np.float16:
                embeddings = embeddings.astype(np.float32)
            embeddings = embeddings / np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12)
        return embeddings.astype(dtype, copy=False).tolist()


_engine: _OnnxEngine | None = None
_engine_lock = threading.Lock()


def embedding_models_dir() -> Path:
    """ONNX 向量模型固定目录"""
    path = STATIC_DIR / 'ai_buddy' / 'embedding_models'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cached_snapshot(model_id: str) -> Path | None:
    """
    查找包含权重、外置张量和分词器的本地快照

    :param model_id: 模型 ID
    :return:
    """
    model = _ONNX_MODELS[model_id]
    cache_dir = embedding_models_dir()
    required_files = (model.weight, *model.external_data, *_REQUIRED_TOKENIZER_FILES)
    for repo in dict.fromkeys((model.repo, model.repo.lower(), model_id)):
        root = cache_dir / ('models--' + repo.replace('/', '--'))
        try:
            revision = (root / 'refs' / 'main').read_text(encoding='utf-8').strip()
        except OSError:
            continue
        if len(revision) != 40 or any(char not in '0123456789abcdef' for char in revision):
            continue
        snapshot = root / 'snapshots' / revision
        if all((snapshot / name).is_file() for name in required_files):
            return snapshot
    return None


def require_onnx_model_downloaded(model_id: str) -> str:
    """
    要求模型已下载到固定目录

    :param model_id: 模型 ID
    :return:
    """
    selected = (model_id or '').strip()
    if selected not in ONNX_EMBEDDING_MODELS:
        raise errors.RequestError(msg='ONNX 向量模型不在目录中')
    if _cached_snapshot(selected) is None:
        raise errors.RequestError(msg='所选 ONNX 向量模型尚未下载')
    return selected


def onnx_embedding_revision(model_id: str) -> str:
    """以实际下载的快照修订号隔离同名模型"""
    snapshot = _cached_snapshot(require_onnx_model_downloaded(model_id))
    if snapshot is None:
        raise ValueError('本地模型快照不可用')
    return snapshot.name


def list_onnx_embedding_options() -> list[dict[str, object]]:
    """列出本地 ONNX 向量模型选项，含体积和下载状态"""
    return [
        {
            'id': model_id,
            'name': model_id,
            'size_gb': model.size_gb,
            'downloaded': _cached_snapshot(model_id) is not None,
        }
        for model_id, model in _ONNX_MODELS.items()
    ]


@dataclass
class OnnxDownloadState:
    """ONNX 向量模型下载状态"""

    status: str = 'idle'
    progress: float = 0.0
    model_id: str = ''
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        """导出下载进度、错误和本地缓存目录"""
        return {
            'status': self.status,
            'progress': self.progress,
            'model_id': self.model_id,
            'error': self.error,
            'cache_dir': str(embedding_models_dir()),
        }


_download_lock = threading.Lock()
_download_state = OnnxDownloadState()


def get_onnx_download_status() -> dict[str, object]:
    """当前 ONNX 下载状态"""
    with _download_lock:
        return _download_state.to_dict()


def _set_download_state(**kwargs: object) -> None:
    """
    在锁保护下更新 ONNX 模型下载状态

    :param kwargs: 额外关键字参数
    :return:
    """
    with _download_lock:
        for key, value in kwargs.items():
            setattr(_download_state, key, value)


def _run_onnx_download(model_id: str) -> None:
    """
    在后台线程下载 ONNX 向量模型

    :param model_id: 模型 ID
    :return:
    """
    model = _ONNX_MODELS[model_id]
    try:
        from huggingface_hub import snapshot_download

        _set_download_state(status='downloading', progress=0.1, model_id=model_id, error=None)
        snapshot_download(
            repo_id=model.repo,
            cache_dir=embedding_models_dir(),
            allow_patterns=[model.weight, *model.external_data, *_REQUIRED_TOKENIZER_FILES, 'special_tokens_map.json'],
            max_workers=1,
        )
        if _cached_snapshot(model_id) is None:
            raise RuntimeError('下载完成但 ONNX 权重、外置张量或分词器不完整')
        _set_download_state(status='done', progress=1.0, model_id=model_id, error=None)
    except Exception as exc:
        _set_download_state(status='failed', progress=0.0, model_id=model_id, error=str(exc))


def start_onnx_download(model_id: str) -> dict[str, object]:
    """
    开始下载 ONNX 向量模型到固定目录

    :param model_id: 模型 ID
    :return:
    """
    selected = (model_id or '').strip()
    if selected not in ONNX_EMBEDDING_MODELS:
        raise errors.RequestError(msg='ONNX 向量模型不在目录中')
    with _download_lock:
        if _download_state.status == 'downloading':
            raise errors.RequestError(msg='已有 ONNX 模型正在下载')
        downloaded = _cached_snapshot(selected) is not None
        _download_state.status = 'done' if downloaded else 'downloading'
        _download_state.progress = 1.0 if downloaded else 0.0
        _download_state.model_id = selected
        _download_state.error = None
    if downloaded:
        return get_onnx_download_status()
    threading.Thread(
        target=_run_onnx_download,
        args=(selected,),
        name='ai-buddy-onnx-download',
        daemon=True,
    ).start()
    return get_onnx_download_status()


def _load_engine(snapshot: Path, model: _OnnxModel) -> _OnnxEngine:
    """
    根据本地模型配置初始化 ONNX 会话和按批次填充的分词器

    :param snapshot: 模型快照
    :param model: 模型配置
    :return:
    """
    from onnxruntime import InferenceSession
    from tokenizers import AddedToken, Padding, Tokenizer, Truncation

    tokenizer = Tokenizer.from_file(str(snapshot / 'tokenizer.json'))
    config = json.loads((snapshot / 'tokenizer_config.json').read_text(encoding='utf-8'))
    truncation = tokenizer.truncation
    limits = [config.get(key) for key in ('model_max_length', 'max_length')]
    tokenizer.truncation = Truncation(
        max_length=min(value for value in limits if type(value) is int and value > 0),
        direction=config.get('truncation_side') or (truncation.direction if truncation else 'right'),
    )
    special_tokens_file = snapshot / 'special_tokens_map.json'
    if special_tokens_file.is_file():
        tokens = json.loads(special_tokens_file.read_text(encoding='utf-8'))
        for value in tokens.values():
            for token in value if isinstance(value, list) else [value]:
                tokenizer.add_special_tokens([AddedToken(**token) if isinstance(token, dict) else token])
    compiled = tokenizer.compile()
    padding = tokenizer.padding
    pad_token = padding.pad_token if padding else config['pad_token']
    pad_id = padding.pad_id if padding else compiled.token_to_id(pad_token)
    if pad_id is None:
        raise ValueError('分词器缺少填充标记')
    batch_padding = Padding(
        direction=config.get('padding_side') or (padding.direction if padding else 'right'),
        pad_id=pad_id,
        pad_type_id=padding.pad_type_id if padding else 0,
        pad_token=pad_token,
        pad_to_multiple_of=padding.pad_to_multiple_of if padding else None,
    )
    session = InferenceSession(str(snapshot / model.weight), providers=['CPUExecutionProvider'])
    return _OnnxEngine(
        snapshot=snapshot,
        session=session,
        tokenizer=compiled,
        padding=batch_padding,
        input_names=frozenset(node.name for node in session.get_inputs()),
        model=model,
    )


def embed_onnx_texts(model_id: str, texts: Sequence[str]) -> list[list[float]]:
    """
    分批使用本地 ONNX 模型生成文本向量

    :param model_id: ONNX 模型 ID
    :param texts: 文本列表
    :return:
    """
    if not texts:
        return []
    selected = model_id.strip()
    if selected not in _ONNX_MODELS:
        raise errors.RequestError(msg='ONNX 向量模型不在目录中')
    snapshot = _cached_snapshot(selected)
    if snapshot is None:
        raise errors.RequestError(msg='所选 ONNX 向量模型尚未下载')
    model = _ONNX_MODELS[selected]
    global _engine
    with _engine_lock:
        if _engine is None or _engine.snapshot != snapshot:
            try:
                _engine = _load_engine(snapshot, model)
            except Exception as exc:
                raise errors.RequestError(msg='本地 ONNX 向量模型加载失败，请确认已下载该模型') from exc
        engine = _engine

    vectors: list[list[float]] = []
    for batch in batched(texts, 32):
        vectors.extend(engine.embed_batch(batch))
    return vectors
