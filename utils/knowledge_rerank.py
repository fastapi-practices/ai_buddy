from __future__ import annotations

from functools import lru_cache
from itertools import batched
from typing import TYPE_CHECKING

from backend.core.path_conf import STATIC_DIR

if TYPE_CHECKING:
    from onnxruntime import InferenceSession
    from tokenizers import CompiledTokenizer

RERANK_DIR = STATIC_DIR / 'ai_buddy' / 'rerank_models' / 'bge-reranker-base'


def has_reranker() -> bool:
    return all((RERANK_DIR / name).is_file() for name in ('tokenizer.json', 'model_quantized.onnx'))


@lru_cache(maxsize=1)
def _engine() -> tuple[CompiledTokenizer, InferenceSession]:
    """本地交叉编码器独立于文档向量模型"""
    from onnxruntime import InferenceSession, SessionOptions
    from tokenizers import Tokenizer, Truncation

    tokenizer = Tokenizer.from_file(str(RERANK_DIR / 'tokenizer.json'))
    tokenizer.truncation = Truncation(max_length=512)
    options = SessionOptions()
    options.intra_op_num_threads = 2
    session = InferenceSession(
        str(RERANK_DIR / 'model_quantized.onnx'), sess_options=options, providers=['CPUExecutionProvider']
    )
    return tokenizer.compile(), session


def rerank_scores(query: str, passages: list[str]) -> list[float]:
    """仅对已核权的候选做有界分批精排"""
    import numpy as np

    from tokenizers import Padding

    tokenizer, session = _engine()
    scores = []
    for batch in batched(passages, 8):
        encoded = tokenizer.encode_batch(
            [(query[:1024], passage[:2400]) for passage in batch], padding=Padding(pad_id=1, pad_token='<pad>')
        )
        inputs = {
            'input_ids': np.array([row.ids for row in encoded], dtype=np.int64),
            'attention_mask': np.array([row.attention_mask for row in encoded], dtype=np.int64),
        }
        logits = session.run(None, inputs)[0].flatten()
        if len(logits) != len(batch) or not np.isfinite(logits).all():
            raise ValueError('重排模型输出无效')
        scores.extend((1 / (1 + np.exp(-np.clip(logits, -60, 60)))).tolist())
    return scores
